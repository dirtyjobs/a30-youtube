/* Allwinner Cedar hardware H.264 decoder for the A30.
 *
 * The A30's vendor kernel exposes the VE through /dev/cedar_dev.  This
 * backend uses Allwinner's CedarX vdecoder API (libvdecoder) and the
 * libVE/libvideoengine/libawh264 libraries.  It is deliberately optional:
 * if anything fails, MiniFin's libavcodec path is still available.
 *
 * Copyright (C) 2026. GPL-2.0-or-later.
 */
#include "video_cedar.h"

#include <libavutil/imgutils.h>
#include <libavutil/pixfmt.h>
#include <libswscale/swscale.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "log.h"
#include "prof.h"
#include "vdecoder.h"
#include "memoryAdapter.h"
#include "sc_interface.h"

/* Declared in libvdecoder's pixel_format.c but not in the public header. */
void ConvertPixelFormat(VideoPicture *in, VideoPicture *out);

struct CedarDec {
    VideoDecoder *dec;
    VideoStreamInfo info;
    VConfig cfg;
    struct ScMemOpsS *memops;
    AVFrame *f;
    VideoPicture *cur;
    int64_t cur_pts;
    int width, height;
    int eos;
    struct SwsContext *sws;

    unsigned char *au;
    size_t au_len, au_cap;
    int64_t au_pts;

    unsigned char *conv_buf;   /* reusable MB32->NV21 frame buffer */
    size_t conv_cap;

    /* diagnostics for the stall watchdog */
    int last_r;
    int n_reschange;
    int n_reqnull;
    int n_calls;
};

static int find_aud(const unsigned char *b, size_t n, size_t start)
{
    for (size_t i = start; i + 3 < n; i++) {
        if (b[i] == 0 && b[i + 1] == 0 && b[i + 2] == 1 &&
            (b[i + 3] & 0x1f) == 9)
            return (int)i;
    }
    return -1;
}

static int feed_au(CedarDec *d, const unsigned char *data, size_t len, int64_t pts)
{
    if (!len) return 0;
    char *p0 = NULL, *p1 = NULL;
    int s0 = 0, s1 = 0;
    if (RequestVideoStreamBuffer(d->dec, (int)len, &p0, &s0, &p1, &s1, 0) != 0) {
        return -1;
    }
    if ((size_t)(s0 + s1) < len) {
        plog("cedar: stream buffer too small");
        return -1;
    }
    size_t copy = len;
    size_t first = copy < (size_t)s0 ? copy : (size_t)s0;
    memcpy(p0, data, first);
    if (copy > first) memcpy(p1, data + first, copy - first);

    VideoStreamDataInfo di;
    memset(&di, 0, sizeof di);
    di.pData = p0;
    di.nLength = (int)len;
    di.bIsFirstPart = 1;
    di.bIsLastPart = 1;
    if (pts > 0) {
        di.nPts = pts;
        di.bValid = 1;
    }
    if (SubmitVideoStreamData(d->dec, &di, 0) != 0) {
        plog("cedar: submit failed");
        return -1;
    }
    return 0;
}

static int take_picture(CedarDec *d, AVFrame **out)
{
    if (!d->cur) {
        if (ValidPictureNum(d->dec, 0) <= 0) return 0;
        d->cur = RequestPicture(d->dec, 0);
        if (!d->cur) { d->n_reqnull++; return 0; }
    }
    VideoPicture *p = d->cur;
    d->cur = NULL;

    av_frame_unref(d->f);
    d->f->format = AV_PIX_FMT_NV21;
    d->f->width = d->width > 0 ? d->width : p->nWidth;
    d->f->height = d->height > 0 ? d->height : p->nHeight;
    d->f->data[0] = (uint8_t *)p->pData0;
    d->f->data[1] = (uint8_t *)p->pData1;
    d->f->data[2] = NULL;
    d->f->linesize[0] = p->nLineStride;
    d->f->linesize[1] = p->nLineStride;
    d->f->linesize[2] = 0;
    d->f->sample_aspect_ratio = (AVRational){ 1, 1 };
    d->f->pts = p->nPts > 0 ? p->nPts : d->cur_pts;
    d->f->best_effort_timestamp = d->f->pts;
    /* Keep the VideoPicture alive until convert/return. */
    d->cur = p;
    *out = d->f;
    return 1;
}

static void return_picture(CedarDec *d)
{
    if (d->cur) {
        ReturnPicture(d->dec, d->cur);
        d->cur = NULL;
    }
}

CedarDec *cedar_open(int width, int height)
{
    CedarDec *d = calloc(1, sizeof *d);
    if (!d) return NULL;
    d->width = width;
    d->height = height;
    d->au_cap = 128 * 1024;
    d->au = malloc(d->au_cap);
    if (!d->au) goto fail;

    AddVDPlugin();
    d->dec = CreateVideoDecoder();
    if (!d->dec) {
        plog("cedar: CreateVideoDecoder failed");
        goto fail;
    }

    d->info.eCodecFormat = VIDEO_CODEC_FORMAT_H264;
    d->info.nWidth = width;
    d->info.nHeight = height;
    d->info.nFrameRate = 24;
    d->info.nFrameDuration = 40000;
    d->info.nAspectRatio = 1;
    d->info.bIsFramePackage = 0;

    d->cfg.eOutputPixelFormat = PIXEL_FORMAT_YUV_MB32_420;
    d->cfg.nVbvBufferSize = 8 * 1024 * 1024;
    d->cfg.nFrameBufferNum = 10;
    d->cfg.memops = MemAdapterGetOpsS();
    d->memops = d->cfg.memops;
    if (d->memops) CdcMemOpen(d->memops);

    if (InitializeVideoDecoder(d->dec, &d->info, &d->cfg) != 0) {
        plog("cedar: InitializeVideoDecoder failed");
        goto fail;
    }
    d->f = av_frame_alloc();
    if (!d->f) goto fail;
    plog("cedar: VE decoder open %dx%d", width, height);
    return d;

fail:
    if (d->dec) DestroyVideoDecoder(d->dec);
    if (d->memops) CdcMemClose(d->memops);
    av_frame_free(&d->f);
    free(d->au);
    free(d);
    return NULL;
}

/* a30-youtube: an AVPacket from the TS demuxer is one access unit; the
 * YouTube H.264 streams carry no AUD NALs, so submit the packet as is. */
int cedar_send(CedarDec *d, const uint8_t *data, int len, int64_t pts)
{
    if (!d || !d->dec || len <= 0) return -1;
    return feed_au(d, data, (size_t)len, pts);
}

int cedar_receive(CedarDec *d, AVFrame **out)
{
    if (!d || !d->dec) return -1;
    if (d->cur) {
        *out = d->f;
        return 1;
    }
    for (int i = 0; i < 4; i++) {
        int r = DecodeVideoStream(d->dec, 0, 0, 0, 0);
        d->last_r = r;
        d->n_calls++;
        if (r == VDECODE_RESULT_RESOLUTION_CHANGE) d->n_reschange++;
        if (take_picture(d, out)) return 1;
        if (r == VDECODE_RESULT_NO_BITSTREAM) break;
        usleep(1000);
    }
    return 0;
}

/* One-line decoder state for the stall diagnostics in ytcedar.c. */
int cedar_state(CedarDec *d, char *buf, int n)
{
    if (!d || !d->dec) { snprintf(buf, n, "closed"); return 0; }
    int v = ValidPictureNum(d->dec, 0);
    int e = EmptyPictureBufferNum(d->dec, 0);
    int t = TotalPictureBufferNum(d->dec, 0);
    int sd = VideoStreamDataSize(d->dec, 0);
    int sf = VideoStreamFrameNum(d->dec, 0);
    snprintf(buf, n, "valid=%d empty=%d total=%d sdata=%d sframe=%d last_r=%d resc=%d reqnull=%d calls=%d",
             v, e, t, sd, sf, d->last_r, d->n_reschange, d->n_reqnull, d->n_calls);
    return v;
}

int cedar_drain(CedarDec *d, AVFrame **out)
{
    if (!d || !d->dec) return -1;
    if (!d->eos) {
        if (d->au_len) {
            feed_au(d, d->au, d->au_len, d->au_pts);
            d->au_len = 0;
        }
        d->eos = 1;
    }
    for (int i = 0; i < 8; i++) {
        int r = DecodeVideoStream(d->dec, 1, 0, 0, 0);
        if (take_picture(d, out)) return 1;
        if (r == VDECODE_RESULT_NO_BITSTREAM) break;
        usleep(1000);
    }
    return 0;
}

int64_t cedar_pts(const AVFrame *f)
{
    return f ? f->pts : 0;
}

int cedar_convert(CedarDec *d, const AVFrame *f, Display *disp)
{
    if (!d || !d->cur || !f) return -1;
    double p_t0 = prof_on ? prof_now() : 0;
    VideoPicture in = *d->cur;
    /* The VE pads pictures to macroblocks (16x16) and reports the real
     * picture in nRightOffset/nBottomOffset: 284x160 comes back as a
     * 288x160 picture, 426x240 as 448x256. The padding is NOT edge
     * replication, it is green garbage, so presenting the padded size put a
     * green bar on the right of YouTube 240p and a smeared stretched strip on
     * Twitch 160p. Convert the padded picture (that is what the MB32 buffer
     * holds) but present only the valid rectangle. */
    int pw = in.nWidth;
    int ph = in.nHeight;
    int w = (in.nRightOffset > 0 && in.nRightOffset <= pw) ? in.nRightOffset : pw;
    int h = (in.nBottomOffset > 0 && in.nBottomOffset <= ph) ? in.nBottomOffset : ph;
    {
        static int lw = -1, lh = -1, lp = -1;
        if (w != lw || h != lh || pw != lp) {
            lw = w; lh = h; lp = pw;
            plog("cedar: picture %dx%d padded %dx%d stride %d (crop l%d r%d t%d b%d)",
                 w, h, pw, ph, in.nLineStride, in.nLeftOffset, in.nRightOffset,
                 in.nTopOffset, in.nBottomOffset);
        }
    }
    int stride = (pw + 15) & ~15;
    int h16 = (ph + 15) & ~15;
    size_t ysize = (size_t)stride * (size_t)h16;
    size_t need = ysize + 2 * (ysize / 4);
    if (d->conv_cap < need) {
        free(d->conv_buf);
        d->conv_buf = NULL;
        d->conv_cap = 0;
        d->conv_buf = (unsigned char *)malloc(need);
        if (d->conv_buf) d->conv_cap = need;
    }
    if (!d->conv_buf) return -1;
    unsigned char *buf = d->conv_buf;

    VideoPicture out;
    memset(&out, 0, sizeof out);
    out.ePixelFormat = PIXEL_FORMAT_NV21;
    out.nWidth = pw;
    out.nHeight = ph;
    out.nLineStride = stride;
    out.pData0 = (char *)buf;
    out.pData1 = (char *)buf + ysize;
    out.pData2 = NULL;
    ConvertPixelFormat(&in, &out);
    double p_t1 = prof_on ? prof_now() : 0;

    int sh = d->height > 0 && d->height <= h ? d->height : h;
    display_present_nv21(disp, buf, buf + ysize, w, sh, stride);
    if (prof_on) {
        prof_t_cvtfmt += p_t1 - p_t0;
        prof_t_convert += prof_now() - p_t0;
    }
    return_picture(d);
    return 0;
}

/* Drop a decoded picture without drawing it (late frame). */
void cedar_discard(CedarDec *d)
{
    if (d) return_picture(d);
}

void cedar_flush(CedarDec *d)
{
    if (!d || !d->dec) return;
    return_picture(d);
    d->au_len = 0;
    d->eos = 0;
    d->cur_pts = 0;
    ResetVideoDecoder(d->dec);
}

void cedar_close(CedarDec *d)
{
    if (!d) return;
    return_picture(d);
    if (d->dec) DestroyVideoDecoder(d->dec);
    if (d->memops) CdcMemClose(d->memops);
    sws_freeContext(d->sws);
    av_frame_free(&d->f);
    free(d->conv_buf);
    free(d->au);
    free(d);
}
