/* ytcedar - hardware (Allwinner Cedar VE) playback engine for the YouTube
 * app on the Miyoo A30.
 *
 * Reads one MPEG-TS (H.264 video + AAC audio) from stdin - the same pipe the
 * app's player.py has always fed to ffplay - and instead of decoding H.264 on
 * the CPU (ffplay), hands video to the Cedar VE through Allwinner's CedarX
 * vdecoder API and draws straight to /dev/fb0 with the 90 degree rotation
 * (display_a30.c). Sound goes out through SDL2's ALSA backend (audio_a30.c).
 *
 * Cedar decode, framebuffer display and SDL audio backends are lifted from
 * Zandengoff's MiniFin-a30 port (github.com/Zandengoff/MiniFin-a30,
 * GPL-2.0-or-later), which is where the A30 pieces were worked out; thanks!
 * The demux/clock loop and threads here are ours (libavformat 3.2, the same
 * FFmpeg the ffplay build used).
 *
 * Structure: a reader thread demuxes stdin into a video queue and an audio
 * queue; the audio thread decodes AAC -> swresample -> SDL queue (so sound
 * never waits on video decode or vsync); the main thread feeds Cedar and
 * presents frames against the audio clock. No input handling: player.py keeps
 * owning the pad (pause = SIGSTOP, seek = restart with a new -ss, quit =
 * SIGTERM).
 *
 * stderr: diagnostics (player.py collects it in ffplay.log).
 * exit: 0 at stream end / SIGTERM, non-zero on fatal error.
 */
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/channel_layout.h>
#include <libswresample/swresample.h>

#include "audio.h"
#include "display.h"
#include "log.h"
#include "prof.h"
#include "video_cedar.h"

static volatile sig_atomic_t g_stop = 0;

static void on_stop(int sig)
{
    (void)sig;
    g_stop = 1;
}

/* ---- packet queues ---------------------------------------------------- */

typedef struct PktNode {
    AVPacket p;
    struct PktNode *next;
} PktNode;

typedef struct {
    PktNode *head, *tail;
    int n;
    int cap;
    pthread_mutex_t m;
    pthread_cond_t c;
} PktQ;

static void q_init(PktQ *q, int cap)
{
    memset(q, 0, sizeof *q);
    q->cap = cap;
    pthread_mutex_init(&q->m, NULL);
    pthread_cond_init(&q->c, NULL);
}

static void q_put(PktQ *q, AVPacket *pkt)   /* takes ownership */
{
    PktNode *n = malloc(sizeof *n);
    if (!n) {
        av_packet_unref(pkt);
        return;
    }
    n->p = *pkt;
    n->next = NULL;
    pthread_mutex_lock(&q->m);
    while (q->n >= q->cap && !g_stop) {   /* bounded: wait for room */
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 100 * 1000000L;
        if (ts.tv_nsec >= 1000000000L) {
            ts.tv_sec += 1;
            ts.tv_nsec -= 1000000000L;
        }
        pthread_cond_timedwait(&q->c, &q->m, &ts);
    }
    if (q->tail)
        q->tail->next = n;
    else
        q->head = n;
    q->tail = n;
    q->n++;
    pthread_cond_broadcast(&q->c);
    pthread_mutex_unlock(&q->m);
}

/* 1 = got a packet; 0 = queue empty and eof set (or stopped). */
static int q_get(PktQ *q, AVPacket *out, const int *eof)
{
    pthread_mutex_lock(&q->m);
    while (!q->head && !*eof && !g_stop) {
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 100 * 1000000L;
        if (ts.tv_nsec >= 1000000000L) {
            ts.tv_sec += 1;
            ts.tv_nsec -= 1000000000L;
        }
        pthread_cond_timedwait(&q->c, &q->m, &ts);
    }
    if (!q->head) {
        pthread_mutex_unlock(&q->m);
        return 0;
    }
    PktNode *n = q->head;
    q->head = n->next;
    if (!q->head)
        q->tail = NULL;
    q->n--;
    *out = n->p;
    free(n);
    pthread_cond_broadcast(&q->c);
    pthread_mutex_unlock(&q->m);
    return 1;
}

/* ---- shared state ------------------------------------------------------ */

typedef struct {
    AVFormatContext *fc;
    int vidx, aidx;
    AVStream *vst;
    PktQ vq, aq;
    int eof;
    AOut *ao;
    double aclock;         /* seconds: end of last audio written */
    int aclock_valid;
    pthread_mutex_t am;
} Ctx;

static double audio_time_now(Ctx *c)
{
    double t;
    pthread_mutex_lock(&c->am);
    t = c->aclock_valid ? c->aclock - aout_queued(c->ao) : -1.0;
    pthread_mutex_unlock(&c->am);
    return t;
}

/* Minimal H.264 SPS geometry parser: Twitch splices its 256x144 ad slate
 * into the channel's TS, so the picture size changes mid-stream and the VE
 * decoder has to be reopened for it. */
typedef struct { const unsigned char *p; int len, bit; } HBit;

static int hb_get(HBit *b, int n)
{
    int v = 0;
    while (n--) {
        if (b->bit >= b->len * 8) return -1;
        v = (v << 1) | ((b->p[b->bit >> 3] >> (7 - (b->bit & 7))) & 1);
        b->bit++;
    }
    return v;
}

static int hb_ue(HBit *b)
{
    int z = 0;
    for (;;) {
        int x = hb_get(b, 1);
        if (x < 0) return -1;
        if (x) break;
        if (++z > 31) return -1;
    }
    if (!z) return 0;
    int v = hb_get(b, z);
    if (v < 0) return -1;
    return ((1 << z) - 1) + v;
}

static int hb_se(HBit *b)
{
    int v = hb_ue(b);
    if (v < 0) return -1;
    return (v & 1) ? (v + 1) / 2 : -(v / 2);
}

static int sps_size(const unsigned char *nal, int len, int *w, int *h)
{
    unsigned char rb[256];
    int n = 0;
    for (int i = 1; i < len && n < (int)sizeof rb; i++) {
        if (i + 2 < len && nal[i] == 0 && nal[i + 1] == 0 && nal[i + 2] == 3) {
            rb[n++] = 0;
            i += 2;
        } else {
            rb[n++] = nal[i];
        }
    }
    HBit b = { rb, n, 0 };
    int profile = hb_get(&b, 8);
    if (profile < 0 || hb_get(&b, 8) < 0 || hb_get(&b, 8) < 0) return 0;
    if (hb_ue(&b) < 0) return 0;
    if (profile == 100 || profile == 110 || profile == 122 || profile == 244 ||
        profile == 44 || profile == 83 || profile == 86 || profile == 118 ||
        profile == 128 || profile == 138 || profile == 139 || profile == 134 ||
        profile == 135) {
        int chroma = hb_ue(&b);
        if (chroma < 0) return 0;
        if (chroma == 3) hb_get(&b, 1);
        if (hb_ue(&b) < 0 || hb_ue(&b) < 0) return 0;
        hb_get(&b, 1);
        if (hb_get(&b, 1) == 1) return 0;   /* scaling lists: not handled */
    }
    if (hb_ue(&b) < 0) return 0;
    int poc = hb_ue(&b);
    if (poc < 0) return 0;
    if (poc == 0) {
        if (hb_ue(&b) < 0) return 0;
    } else if (poc == 1) {
        hb_get(&b, 1);
        if (hb_se(&b) < 0 || hb_se(&b) < 0) return 0;
        int k = hb_ue(&b);
        if (k < 0) return 0;
        for (int i = 0; i < k; i++)
            if (hb_se(&b) < 0) return 0;
    }
    if (hb_ue(&b) < 0) return 0;
    hb_get(&b, 1);
    int pw = hb_ue(&b), ph = hb_ue(&b);
    if (pw < 0 || ph < 0) return 0;
    int fmo = hb_get(&b, 1);
    if (fmo < 0) return 0;
    if (!fmo) hb_get(&b, 1);
    hb_get(&b, 1);
    int crop = hb_get(&b, 1);
    if (crop < 0) return 0;
    int l = 0, r = 0, t = 0, bo = 0;
    if (crop) {
        l = hb_ue(&b); r = hb_ue(&b); t = hb_ue(&b); bo = hb_ue(&b);
        if (l < 0 || r < 0 || t < 0 || bo < 0) return 0;
    }
    *w = (pw + 1) * 16 - 2 * (l + r);
    *h = (2 - fmo) * (ph + 1) * 16 - 2 * (t + bo);
    return 1;
}

/* Geometry from an SPS carried by this access unit, if it has one. */
static int au_sps_size(const unsigned char *p, int n, int *w, int *h)
{
    for (int i = 0; i + 4 < n; i++) {
        if (p[i] != 0 || p[i + 1] != 0) continue;
        int off;
        if (p[i + 2] == 1) off = i + 3;
        else if (p[i + 2] == 0 && p[i + 3] == 1) off = i + 4;
        else continue;
        if (off < n && (p[off] & 0x1f) == 7 && sps_size(p + off, n - off, w, h))
            return 1;
        i = off;
    }
    return 0;
}

typedef struct {
    Ctx *c;
    AVCodecContext *actx;
    SwrContext *swr;
    int out_rate;
} AudioArgs;

static void *reader_thread(void *arg)
{
    Ctx *c = arg;
    while (!g_stop) {
        AVPacket pkt;
        int r = av_read_frame(c->fc, &pkt);
        if (r < 0) {
            pthread_mutex_lock(&c->vq.m);
            c->eof = 1;
            pthread_cond_broadcast(&c->vq.c);
            pthread_cond_broadcast(&c->aq.c);
            pthread_mutex_unlock(&c->vq.m);
            plog("ytcedar: demux end (%d)", r);
            return NULL;
        }
        if (pkt.stream_index == c->vidx)
            q_put(&c->vq, &pkt);
        else if (pkt.stream_index == c->aidx)
            q_put(&c->aq, &pkt);
        else
            av_packet_unref(&pkt);
    }
    pthread_mutex_lock(&c->vq.m);
    c->eof = 1;
    pthread_cond_broadcast(&c->vq.c);
    pthread_cond_broadcast(&c->aq.c);
    pthread_mutex_unlock(&c->vq.m);
    return NULL;
}

static void *audio_thread(void *arg)
{
    AudioArgs *a = arg;
    Ctx *c = a->c;
    AVFrame *af = av_frame_alloc();
    static uint8_t pcmbuf[1 << 16];
    AVPacket pkt;
    while (!g_stop && q_get(&c->aq, &pkt, &c->eof)) {
        int64_t pts = -1;
        if (pkt.pts != AV_NOPTS_VALUE)
            pts = av_rescale_q(pkt.pts, c->fc->streams[c->aidx]->time_base, AV_TIME_BASE_Q);
        AVPacket ap = pkt;
        while (ap.size > 0 && !g_stop) {
            int got = 0;
            av_frame_unref(af);
            int used = avcodec_decode_audio4(a->actx, af, &got, &ap);
            if (used < 0)
                break;
            ap.data += used;
            ap.size -= used;
            if (got) {
                uint8_t *outp[1] = { pcmbuf };
                int frames = swr_convert(a->swr, outp, (int)(sizeof pcmbuf / 4),
                                         (const uint8_t **)af->extended_data, af->nb_samples);
                if (frames > 0) {
                    if (aout_write(c->ao, (const int16_t *)pcmbuf, frames) < 0)
                        break;
                    pthread_mutex_lock(&c->am);
                    if (pts >= 0) {
                        double end = pts / 1e6 + (double)frames / a->out_rate;
                        if (!c->aclock_valid || end > c->aclock)
                            c->aclock = end;
                        c->aclock_valid = 1;
                    }
                    pthread_mutex_unlock(&c->am);
                }
            }
        }
        av_packet_unref(&pkt);
    }
    av_frame_free(&af);
    return NULL;
}

int main(int argc, char **argv)
{
    Ctx c;
    memset(&c, 0, sizeof c);
    pthread_mutex_init(&c.am, NULL);
    Display *disp = NULL;
    CedarDec *cedar = NULL;
    int dec_w = 0, dec_h = 0;
    pthread_t rthr, athr;
    int have_r = 0, have_a = 0;
    int stall = 0;
    AudioArgs aa;
    memset(&aa, 0, sizeof aa);

    (void)argc;
    (void)argv;

    {
        struct sigaction sa;
        memset(&sa, 0, sizeof sa);
        sa.sa_handler = on_stop;          /* no SA_RESTART: interrupt the read */
        sigaction(SIGTERM, &sa, NULL);
        sigaction(SIGINT, &sa, NULL);
    }
    signal(SIGPIPE, SIG_IGN);

    av_register_all();
    av_log_set_level(AV_LOG_ERROR);
    prof_init();

    if (avformat_open_input(&c.fc, "pipe:0", NULL, NULL) < 0) {
        plog("ytcedar: cannot open stdin as media");
        return 2;
    }
    if (avformat_find_stream_info(c.fc, NULL) < 0) {
        plog("ytcedar: no stream info");
        avformat_close_input(&c.fc);
        return 2;
    }
    c.vidx = av_find_best_stream(c.fc, AVMEDIA_TYPE_VIDEO, -1, -1, NULL, 0);
    c.aidx = av_find_best_stream(c.fc, AVMEDIA_TYPE_AUDIO, -1, -1, NULL, 0);
    plog("ytcedar: video stream %d audio stream %d", c.vidx, c.aidx);
    q_init(&c.vq, 120);
    q_init(&c.aq, 300);

    disp = display_open(0);
    if (!disp) {
        plog("ytcedar: framebuffer unavailable");
        avformat_close_input(&c.fc);
        return 3;
    }

    if (c.vidx >= 0) {
        c.vst = c.fc->streams[c.vidx];
        int vw = c.vst->codec->width;
        int vh = c.vst->codec->height;
        double sar = 1.0;
        AVRational r = av_guess_sample_aspect_ratio(c.fc, c.vst, NULL);
        if (r.num > 0 && r.den > 0)
            sar = av_q2d(r);
        plog("ytcedar: video %dx%d sar %.3f codec %d", vw, vh, sar, (int)c.vst->codec->codec_id);
        if (vw > 0 && vh > 0) {
            display_set_video(disp, vw, vh, sar);
            cedar = cedar_open(vw, vh);
            if (!cedar)
                plog("ytcedar: Cedar VE open failed - no video");
            else {
                dec_w = vw;
                dec_h = vh;
            }
        }
    }

    if (c.aidx >= 0) {
        AVStream *ast = c.fc->streams[c.aidx];
        AVCodec *ac = avcodec_find_decoder(ast->codec->codec_id);
        if (ac) {
            aa.actx = avcodec_alloc_context3(ac);
            if (aa.actx && avcodec_copy_context(aa.actx, ast->codec) >= 0 &&
                avcodec_open2(aa.actx, ac, NULL) >= 0) {
                if (aa.actx->channel_layout == 0)
                    aa.actx->channel_layout = av_get_default_channel_layout(aa.actx->channels);
                c.ao = aout_open(aa.actx->sample_rate);
                if (c.ao) {
                    aa.out_rate = aout_rate(c.ao);
                    aa.swr = swr_alloc_set_opts(NULL, AV_CH_LAYOUT_STEREO, AV_SAMPLE_FMT_S16,
                                                aa.out_rate, aa.actx->channel_layout,
                                                aa.actx->sample_fmt, aa.actx->sample_rate, 0, NULL);
                    if (!aa.swr || swr_init(aa.swr) < 0) {
                        plog("ytcedar: resampler failed");
                        if (aa.swr) swr_free(&aa.swr);
                        aa.swr = NULL;
                    }
                    plog("ytcedar: audio %d Hz %d ch fmt %d -> %d Hz s16", aa.actx->sample_rate,
                         aa.actx->channels, (int)aa.actx->sample_fmt, aa.out_rate);
                } else {
                    plog("ytcedar: no audio output device");
                }
                if (!c.ao || !aa.swr) {
                    avcodec_free_context(&aa.actx);
                    aa.actx = NULL;
                }
            } else {
                plog("ytcedar: audio decoder failed to open");
                if (aa.actx) avcodec_free_context(&aa.actx);
                aa.actx = NULL;
            }
        }
        aa.c = &c;
    }

    if (pthread_create(&rthr, NULL, reader_thread, &c) == 0)
        have_r = 1;
    if (aa.actx && c.ao && aa.swr && pthread_create(&athr, NULL, audio_thread, &aa) == 0)
        have_a = 1;

    /* video: main thread */
    {
        double t0 = -1, v0 = 0;
        int64_t first_vpts = -1;
        AVPacket pkt;
        int send_fails = 0;
        double fail_t0 = 0;
        int pkts_since_pic = 0;
        double last_pic_wall = now_sec();
        while (!g_stop && cedar) {
            if (!q_get(&c.vq, &pkt, &c.eof))
                break;
            int64_t pts = -1;
            if (pkt.pts != AV_NOPTS_VALUE)
                pts = av_rescale_q(pkt.pts, c.vst->time_base, AV_TIME_BASE_Q);
            /* mid-stream SPS with a different geometry (Twitch ad slate):
             * reopen the decoder at the new size instead of stalling on it */
            {
                int sw = 0, sh = 0;
                if (au_sps_size(pkt.data, pkt.size, &sw, &sh) && sw > 0 && sh > 0 &&
                    (sw != dec_w || sh != dec_h)) {
                    plog("ytcedar: video %dx%d -> %dx%d, reopening decoder",
                         dec_w, dec_h, sw, sh);
                    cedar_close(cedar);
                    cedar = NULL;
                    dec_w = sw;
                    dec_h = sh;
                    display_set_video(disp, sw, sh, 1.0);
                    cedar = cedar_open(sw, sh);
                    if (!cedar) {
                        plog("ytcedar: Cedar VE open failed for %dx%d", sw, sh);
                        break;
                    }
                    first_vpts = -1;
                    pkts_since_pic = 0;
                    last_pic_wall = now_sec();
                }
            }
            if (cedar_send(cedar, pkt.data, pkt.size, pts) < 0) {
                /* The VE's input buffer is full and stays full: the decoder
                 * has stopped consuming packets (seen after a Twitch ad
                 * break, where the ad slate and the channel have different
                 * SPS/resolution and the H.264 decoder wedges). Ask the app
                 * for a fresh restart instead of looping forever. */
                if (send_fails++ == 0) {
                    plog("ytcedar: cedar_send failed (input buffer full)");
                    fail_t0 = now_sec();
                }
                /* Packets arrive at stream rate (33 ms at 30 fps), so 200
                 * failures alone is ~7 s. Also fire after 0.8 s once a run is
                 * clearly established, to keep the freeze short. */
                if (send_fails >= 200 ||
                    (send_fails >= 10 && now_sec() - fail_t0 > 0.8)) {
                    plog("ytcedar: video stalled, requesting restart");
                    stall = 1;
                    g_stop = 1;
                    break;
                }
            } else {
                send_fails = 0;
                pkts_since_pic++;
                if (pkts_since_pic == 25 || pkts_since_pic == 150) {
                    char sb[128];
                    cedar_state(cedar, sb, sizeof sb);
                    plog("ytcedar: %d packets without a picture (%s)",
                         pkts_since_pic, sb);
                }
            }
            av_packet_unref(&pkt);
            AVFrame *vf = NULL;
            while (cedar_receive(cedar, &vf) > 0 && !g_stop) {
                pkts_since_pic = 0;
                last_pic_wall = now_sec();
                int64_t vp = cedar_pts(vf);
                double vt = vp > 0 ? vp / 1e6 : -1.0;
                int drop = 0;
                if (vt >= 0) {
                    if (first_vpts < 0) {
                        first_vpts = vp;
                        t0 = now_sec();
                        v0 = vt;
                    }
                    /* Wait for the clock: the audio clock while sound is
                     * playing, otherwise wall time from the first frame. */
                    double wait_since = now_sec();
                    for (;;) {
                        if (g_stop)
                            break;
                        if (now_sec() - wait_since > 2.0) {
                            drop = 1;       /* audio clock stalled: present nothing */
                            break;
                        }
                        double at = audio_time_now(&c);
                        if (at >= 0) {
                            if (at >= vt - 0.02) {
                                if (at - vt > 0.30)
                                    drop = 1;   /* far behind: skip presenting */
                                break;
                            }
                            usleep(15000);
                        } else {
                            double now_ = now_sec();
                            double due = t0 + (vt - v0);
                            if (now_ >= due - 0.001)
                                break;
                            double w = due - now_;
                            usleep((useconds_t)(w > 0.05 ? 5e4 : (w > 0.0005 ? w * 1e6 : 1000)));
                        }
                    }
                }
                if (!drop) {
                    cedar_convert(cedar, vf, disp);   /* draws + flips */
                    prof_frames++;
                } else {
                    cedar_discard(cedar);             /* late frame: skip all work */
                }
                if (prof_on && (++prof_recv % 100) == 0)
                    prof_report("live");
            }
            /* Silent stall: the VE keeps accepting packets but emits no
             * pictures. The packet count alone can trip while the VE is just
             * behind a burst of packets, so also require that no picture
             * arrived for 4 s of wall time. Pause-safe: nothing is counted
             * while SIGSTOPped. */
            if (pkts_since_pic >= 60 && now_sec() - last_pic_wall > 4.0) {
                char sb[128];
                cedar_state(cedar, sb, sizeof sb);
                plog("ytcedar: no video frames for %d packets, %.1f s (%s), requesting restart",
                     pkts_since_pic, now_sec() - last_pic_wall, sb);
                stall = 1;
                g_stop = 1;
                break;
            }
        }
    }

    if (have_r) {
        pthread_mutex_lock(&c.vq.m);
        c.eof = 1;
        pthread_cond_broadcast(&c.vq.c);
        pthread_cond_broadcast(&c.aq.c);
        pthread_mutex_unlock(&c.vq.m);
        pthread_join(rthr, NULL);
    }
    if (have_a)
        pthread_join(athr, NULL);

    plog("ytcedar: end stop=%d", (int)g_stop);
    if (cedar && !g_stop) {
        AVFrame *vf = NULL;
        int guard = 60;
        while (guard-- > 0) {
            if (cedar_drain(cedar, &vf) <= 0)
                break;
            cedar_convert(cedar, vf, disp);
            usleep(15000);
        }
    }
    if (cedar)
        cedar_close(cedar);
    if (c.ao) {
        double q = aout_queued(c.ao);
        if (q > 0 && !g_stop)
            usleep((useconds_t)(q * 1e6));
        aout_close(c.ao);
    }
    if (aa.swr)
        swr_free(&aa.swr);
    if (aa.actx)
        avcodec_free_context(&aa.actx);
    display_close(disp);
    avformat_close_input(&c.fc);
    return stall ? 4 : 0;
}
