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
 * The demux/clock loop here is ours (libavformat 3.2, same FFmpeg the ffplay
 * build used).
 *
 * No input handling: player.py keeps owning the pad (pause = SIGSTOP,
 * seek = restart with a new -ss, quit = SIGTERM), exactly as with ffplay.
 *
 * stderr: diagnostics (player.py collects it in ffplay.log).
 * exit: 0 at stream end, non-zero on fatal error.
 */
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/channel_layout.h>
#include <libswresample/swresample.h>

#include "audio.h"
#include "display.h"
#include "log.h"
#include "video_cedar.h"

static volatile sig_atomic_t g_stop = 0;

static void on_stop(int sig)
{
    (void)sig;
    g_stop = 1;
}

int main(int argc, char **argv)
{
    AVFormatContext *fc = NULL;
    AVCodecContext *actx = NULL;
    struct SwsContext *dummy_sws = NULL;
    SwrContext *swr = NULL;
    AOut *ao = NULL;
    Display *disp = NULL;
    CedarDec *cedar = NULL;
    AVFrame *af = NULL;
    AVStream *vst = NULL;
    int vidx, aidx;
    int vw = 0, vh = 0, out_rate = 0;
    int eof = 0;
    double t0 = -1, v0 = 0;
    int64_t first_vpts = -1;
    static uint8_t pcmbuf[1 << 16];

    (void)argc;
    (void)argv;
    (void)dummy_sws;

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

    if (avformat_open_input(&fc, "pipe:0", NULL, NULL) < 0) {
        plog("ytcedar: cannot open stdin as media");
        return 2;
    }
    if (avformat_find_stream_info(fc, NULL) < 0) {
        plog("ytcedar: no stream info");
        avformat_close_input(&fc);
        return 2;
    }
    vidx = av_find_best_stream(fc, AVMEDIA_TYPE_VIDEO, -1, -1, NULL, 0);
    aidx = av_find_best_stream(fc, AVMEDIA_TYPE_AUDIO, -1, -1, NULL, 0);
    plog("ytcedar: video stream %d audio stream %d", vidx, aidx);

    disp = display_open(0);
    if (!disp) {
        plog("ytcedar: framebuffer unavailable");
        avformat_close_input(&fc);
        return 3;
    }

    if (vidx >= 0) {
        vst = fc->streams[vidx];
        vw = vst->codec->width;
        vh = vst->codec->height;
        double sar = 1.0;
        AVRational r = av_guess_sample_aspect_ratio(fc, vst, NULL);
        if (r.num > 0 && r.den > 0)
            sar = av_q2d(r);
        plog("ytcedar: video %dx%d sar %.3f codec %d", vw, vh, sar, (int)vst->codec->codec_id);
        if (vw > 0 && vh > 0) {
            display_set_video(disp, vw, vh, sar);
            cedar = cedar_open(vw, vh);
            if (!cedar)
                plog("ytcedar: Cedar VE open failed - no video");
        }
    }

    if (aidx >= 0) {
        AVStream *ast = fc->streams[aidx];
        AVCodec *ac = avcodec_find_decoder(ast->codec->codec_id);
        if (ac) {
            actx = avcodec_alloc_context3(ac);
            if (actx && avcodec_copy_context(actx, ast->codec) >= 0 &&
                avcodec_open2(actx, ac, NULL) >= 0) {
                if (actx->channel_layout == 0)
                    actx->channel_layout = av_get_default_channel_layout(actx->channels);
                ao = aout_open(actx->sample_rate);
                if (ao) {
                    out_rate = aout_rate(ao);
                    swr = swr_alloc_set_opts(NULL, AV_CH_LAYOUT_STEREO, AV_SAMPLE_FMT_S16, out_rate,
                                             actx->channel_layout, actx->sample_fmt,
                                             actx->sample_rate, 0, NULL);
                    if (!swr || swr_init(swr) < 0) {
                        plog("ytcedar: resampler failed");
                        if (swr) swr_free(&swr);
                    }
                    plog("ytcedar: audio %d Hz %d ch fmt %d -> %d Hz s16", actx->sample_rate,
                         actx->channels, (int)actx->sample_fmt, out_rate);
                } else {
                    plog("ytcedar: no audio output device");
                }
            } else {
                plog("ytcedar: audio decoder failed to open");
                if (actx) avcodec_free_context(&actx);
                actx = NULL;
            }
        }
    }

    af = av_frame_alloc();

    while (!eof && !g_stop) {
        AVPacket pkt;
        int r = av_read_frame(fc, &pkt);
        if (r < 0) {
            eof = 1;
            break;
        }
        if (vidx >= 0 && pkt.stream_index == vidx) {
            if (cedar) {
                int64_t pts = -1;
                if (pkt.pts != AV_NOPTS_VALUE)
                    pts = av_rescale_q(pkt.pts, vst->time_base, AV_TIME_BASE_Q);
                if (cedar_send(cedar, pkt.data, pkt.size, pts) < 0)
                    plog("ytcedar: cedar_send failed");
                AVFrame *vf = NULL;
                while (cedar_receive(cedar, &vf) > 0 && !g_stop) {
                    int64_t vp = cedar_pts(vf);
                    double vt = vp > 0 ? vp / 1e6 : -1.0;
                    if (vt >= 0) {
                        if (first_vpts < 0) {
                            first_vpts = vp;
                            t0 = now_sec();
                            v0 = vt;
                        }
                        double due = t0 + (vt - v0);
                        double w = due - now_sec();
                        while (w > 0.001 && !g_stop) {
                            usleep((useconds_t)(w * 1e6 > 5e4 ? 5e4 : w * 1e6));
                            w = due - now_sec();
                        }
                        if (g_stop)
                            break;
                    }
                    cedar_convert(cedar, vf, disp);
                    display_present(disp);
                }
            }
            av_packet_unref(&pkt);
        } else if (actx && ao && swr && pkt.stream_index == aidx) {
            AVPacket ap = pkt;
            while (ap.size > 0) {
                int got = 0;
                av_frame_unref(af);
                int used = avcodec_decode_audio4(actx, af, &got, &ap);
                if (used < 0)
                    break;
                ap.data += used;
                ap.size -= used;
                if (got) {
                    uint8_t *outp[1] = { pcmbuf };
                    int out_frames = swr_convert(swr, outp, (int)(sizeof pcmbuf / 4),
                                                 (const uint8_t **)af->extended_data,
                                                 af->nb_samples);
                    if (out_frames > 0)
                        aout_write(ao, (const int16_t *)pcmbuf, out_frames);
                }
            }
            av_packet_unref(&pkt);
        } else {
            av_packet_unref(&pkt);
        }
    }

    plog("ytcedar: stream end");
    if (cedar) {
        AVFrame *vf = NULL;
        int guard = 60;
        while (guard-- > 0) {
            if (cedar_drain(cedar, &vf) <= 0)
                break;
            cedar_convert(cedar, vf, disp);
            display_present(disp);
            usleep(15000);
        }
        cedar_close(cedar);
    }
    if (ao) {
        double q = aout_queued(ao);
        if (q > 0)
            usleep((useconds_t)(q * 1e6));
        aout_close(ao);
    }
    if (swr)
        swr_free(&swr);
    if (actx)
        avcodec_free_context(&actx);
    display_close(disp);
    av_frame_free(&af);
    avformat_close_input(&fc);
    return 0;
}
