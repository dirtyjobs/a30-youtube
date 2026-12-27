/* display_a30.c -- the Miyoo A30 screen for minifin-player.
 *
 * The player, its OSD and the video scaler all work in a logical 640x480
 * ARGB frame. The A30's panel is a 480x640 portrait framebuffer mounted a
 * quarter turn from the logical screen, so this backend composes the frame
 * on the CPU and turns it 90 degrees counter-clockwise into /dev/fb0 (the
 * same mapping the A30 ports use). There is no MI_GFX or MMA here.
 *
 * The framebuffer is double-buffered when the driver gives two pages, and
 * written in place when it gives one. Rotation is done in 16x16 tiles so
 * the strided writes stay in cache.
 *
 * Copyright (C) 2026 Zaki. GPL-2.0-or-later. */
#include "display.h"

#include <fcntl.h>
#include <linux/fb.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#if defined(__ARM_NEON) || defined(__ARM_NEON__)
#include <arm_neon.h>
#endif

#include "log.h"
#include "prof.h"

#define LOGW 640
#define LOGH 480

enum { ROT_180 = 0, ROT_90CCW = 1 };

struct Display {
    int fd;
    struct fb_var_screeninfo v;
    struct fb_fix_screeninfo f;
    uint8_t *mem;
    size_t memlen;
    int fbW, fbH, fbStride; /* stride in pixels */
    int pageSize, pages, page, rot;
    int origY;
    int W, H; /* logical screen size */

    int vx, vy, vw, vh; /* video rectangle, logical screen coordinates */
    uint32_t *frame;    /* composed 640x480 frame */
    uint32_t *stage;    /* video rectangle, written by the CPU scaler */
    size_t stage_cap;

    Canvas osd;
    OsdRect rects[OSD_MAX_RECTS];
    int nrects;

    /* display_present_nv21 mapping tables + scratch band */
    uint16_t sx[LOGW], uvx[LOGW], sy[LOGH];
    int map_sw, map_sh, map_vw, map_vh;
    int bars_dirty;
    uint32_t band[64][LOGW] __attribute__((aligned(32)));
};

static Display *g_disp; /* for display_emergency_blank */

static inline uint32_t blend(uint32_t under, uint32_t over)
{
    uint32_t a = over >> 24, ia = 255 - a;
    uint32_t rb = ((over & 0xff00ff) * a + (under & 0xff00ff) * ia) >> 8 & 0xff00ff;
    uint32_t g = ((over & 0x00ff00) * a + (under & 0x00ff00) * ia) >> 8 & 0x00ff00;
    return 0xff000000 | rb | g;
}

Display *display_open(int hw)
{
    (void)hw;
    Display *d = calloc(1, sizeof *d);
    if (!d) return NULL;
    d->fd = open("/dev/fb0", O_RDWR | O_CLOEXEC);
    if (d->fd < 0 || ioctl(d->fd, FBIOGET_FSCREENINFO, &d->f) < 0 ||
        ioctl(d->fd, FBIOGET_VSCREENINFO, &d->v) < 0) {
        plog("display: cannot open /dev/fb0");
        if (d->fd >= 0) close(d->fd);
        free(d);
        return NULL;
    }
    d->fbW = (int)d->v.xres;
    d->fbH = (int)d->v.yres;
    if (d->v.bits_per_pixel != 32 || d->fbW <= 0 || d->fbH <= 0) {
        plog("display: unsupported framebuffer %ux%u %u bpp", d->v.xres, d->v.yres, d->v.bits_per_pixel);
        close(d->fd);
        free(d);
        return NULL;
    }
    if (d->fbW == LOGW && d->fbH == LOGH) {
        d->rot = ROT_180;
    } else if (d->fbW == LOGH && d->fbH == LOGW) {
        d->rot = ROT_90CCW;
    } else {
        plog("display: unsupported framebuffer %dx%d", d->fbW, d->fbH);
        close(d->fd);
        free(d);
        return NULL;
    }
    d->fbStride = (int)(d->f.line_length / 4);
    if (d->fbStride < d->fbW) d->fbStride = d->fbW;
    d->pageSize = d->fbStride * d->fbH * 4; /* bytes: line length x height */
    d->pages = d->v.yres ? (int)(d->v.yres_virtual / d->v.yres) : 1;
    if (d->pages < 1) d->pages = 1;
    if ((size_t)d->pageSize * (size_t)d->pages > d->f.smem_len)
        d->pages = (int)(d->f.smem_len / (size_t)d->pageSize);
    if (d->pages < 1) d->pages = 1;
    d->memlen = (size_t)d->pageSize * (size_t)d->pages;
    d->mem = mmap(NULL, d->memlen, PROT_READ | PROT_WRITE, MAP_SHARED, d->fd, 0);
    if (d->mem == MAP_FAILED) {
        plog("display: cannot mmap /dev/fb0");
        d->mem = NULL;
        close(d->fd);
        free(d);
        return NULL;
    }
    d->origY = (int)d->v.yoffset;
    d->page = d->v.yoffset >= d->v.yres ? 1 : 0;
    if (d->page >= d->pages) d->page = 0;
    d->W = LOGW;
    d->H = LOGH;
    d->frame = calloc((size_t)LOGW * LOGH, 4);
    d->osd.w = LOGW;
    d->osd.h = LOGH;
    d->osd.stride = LOGW;
    d->osd.px = calloc((size_t)LOGW * LOGH, 4);
    if (!d->frame || !d->osd.px) {
        plog("display: out of memory");
        free(d->frame);
        free(d->osd.px);
        munmap(d->mem, d->memlen);
        close(d->fd);
        free(d);
        return NULL;
    }
    d->vw = LOGW;
    d->vh = LOGH;
    d->bars_dirty = 1;
    g_disp = d;
    plog("display: framebuffer %dx%d %d page(s), logical %dx%d, %s", d->fbW, d->fbH, d->pages, LOGW, LOGH,
         d->rot == ROT_90CCW ? "90 CCW" : "180");
    return d;
}

int display_hw(const Display *d) { (void)d; return 0; }

int display_set_video(Display *d, int src_w, int src_h, double sar)
{
    double dar;
    int w, h;
    if (src_w <= 0 || src_h <= 0) return -1;
    if (!(sar > 0.1 && sar < 10)) sar = 1;
    dar = src_w * sar / src_h;
    if (dar * d->H >= d->W) { /* wider than the screen: bars above and below */
        w = d->W;
        h = (int)(d->W / dar + 0.5);
    } else {
        h = d->H;
        w = (int)(d->H * dar + 0.5);
    }
    w = (w + 8) & ~15;
    if (w > d->W) w = d->W;
    if (w < 16) w = 16;
    h &= ~1;
    if (h > d->H) h = d->H;
    if (h < 2) h = 2;
    d->vw = w;
    d->vh = h;
    d->vx = ((d->W - w) / 2) & ~1;
    d->vy = ((d->H - h) / 2) & ~1;

    size_t need = (size_t)w * h * 4;
    if (d->stage_cap < need) {
        free(d->stage);
        d->stage = NULL;
        /* FFmpeg 3.2's NEON NV21->BGRA converter stores rows with VST4
         * alignment hints (16-byte), so the stage buffer must be 32-byte
         * aligned: calloc only guarantees 8 bytes on armhf and the trap
         * lands on the first frame of some widths (e.g. 640x480). */
        if (posix_memalign((void **)&d->stage, 32, (size_t)d->W * d->H * 4) != 0)
            d->stage = NULL;
        if (d->stage)
            memset(d->stage, 0, (size_t)d->W * d->H * 4);
        if (!d->stage) {
            d->stage_cap = 0;
            return -1;
        }
        d->stage_cap = (size_t)d->W * d->H * 4;
    }
    plog("display: video %dx%d sar %.3f -> %dx%d at %d,%d", src_w, src_h, sar, w, h, d->vx, d->vy);
    d->bars_dirty = 1;
    return 0;
}

void display_video_rect(const Display *d, int *x, int *y, int *w, int *h)
{
    *x = d->vx;
    *y = d->vy;
    *w = d->vw;
    *h = d->vh;
}

uint32_t *display_stage(Display *d, uint64_t *phys, int *stride_px)
{
    if (phys) *phys = 0;
    if (stride_px) *stride_px = d->vw;
    return d->stage;
}

void display_stage_written(Display *d) { (void)d; }

void display_set_source_yuv(Display *d, uint64_t phys, int stride_bytes, int x, int y, int w, int h)
{
    (void)d; (void)phys; (void)stride_bytes; (void)x; (void)y; (void)w; (void)h;
}

uint8_t *display_yuv_buffer(Display *d, int w, int h, int *stride_bytes)
{
    (void)d; (void)w; (void)h; (void)stride_bytes;
    return NULL;
}

void *display_mma_alloc(size_t len, uint64_t *phys)
{
    (void)len; (void)phys;
    return NULL;
}

void display_mma_free(void *vir, uint64_t phys, size_t len)
{
    (void)vir; (void)phys; (void)len;
}

Canvas *display_osd(Display *d) { return &d->osd; }

void display_osd_changed(Display *d, const OsdRect *rects, int n)
{
    if (n > OSD_MAX_RECTS) n = OSD_MAX_RECTS;
    memcpy(d->rects, rects, sizeof *rects * (size_t)n);
    d->nrects = n;
}

/* compose builds the upright 640x480 frame: black bars, the video rectangle
 * and the alpha-blended OSD rectangles. */
static void compose(Display *d)
{
    for (int y = 0; y < LOGH; y++) {
        uint32_t *line = d->frame + (size_t)y * LOGW;
        for (int x = 0; x < LOGW; x++) line[x] = 0xff000000;
        if (d->stage && y >= d->vy && y < d->vy + d->vh) {
            const uint32_t *s = d->stage + (size_t)(y - d->vy) * d->vw;
            memcpy(line + d->vx, s, (size_t)d->vw * 4);
        }
        for (int i = 0; i < d->nrects; i++) {
            const OsdRect *r = &d->rects[i];
            if (y < r->y || y >= r->y + r->h) continue;
            const uint32_t *o = d->osd.px + (size_t)y * d->osd.stride;
            for (int x = r->x; x < r->x + r->w && x < LOGW; x++)
                if (o[x] >> 24) line[x] = blend(line[x], o[x]);
        }
    }
}

/* blit turns the upright frame onto the panel. */
static void blit(Display *d, int page)
{
    uint32_t *base = (uint32_t *)(d->mem + (size_t)page * (size_t)d->pageSize);
    if (d->rot == ROT_180) {
        for (int y = 0; y < LOGH; y++) {
            const uint32_t *s = d->frame + (size_t)y * LOGW;
            uint32_t *dst = base + (size_t)(LOGH - 1 - y) * d->fbStride;
            for (int x = 0; x < LOGW; x++) dst[LOGW - 1 - x] = s[x];
        }
        return;
    }
    const int tile = 16;
    for (int ty = 0; ty < LOGH; ty += tile) {
        int ymax = ty + tile < LOGH ? ty + tile : LOGH;
        for (int tx = 0; tx < LOGW; tx += tile) {
            int xmax = tx + tile < LOGW ? tx + tile : LOGW;
            for (int y = ty; y < ymax; y++) {
                const uint32_t *s = d->frame + (size_t)y * LOGW;
                for (int x = tx; x < xmax; x++)
                    base[(size_t)(d->fbH - 1 - x) * d->fbStride + y] = s[x];
            }
        }
    }
}

void display_present(Display *d)
{
    double p0 = prof_on ? prof_now() : 0;
    compose(d);
    double p1 = prof_on ? prof_now() : 0;
    int next = d->pages > 1 ? (d->page + 1) % d->pages : 0;
    blit(d, next);
    if (prof_on) {
        double p2 = prof_now();
        prof_t_compose += p1 - p0;
        prof_t_blit += p2 - p1;
        prof_t_present += p2 - p0;
    }
    if (d->pages > 1) {
        d->v.yoffset = (unsigned)(next * d->fbH);
        ioctl(d->fd, FBIOPAN_DISPLAY, &d->v);
    }
    d->page = next;
}

/* ---- NV21 straight to the panel (ytcedar) ------------------------------ */

#if defined(__ARM_NEON) || defined(__ARM_NEON__)
/* 8 NV21 pixels -> 8 BGRA words (bytes B,G,R,A = 0xFFRRGGBB little-endian).
 * ys/vs: the source row; sx/uvx: column maps for these 8 output pixels;
 * direct=1 when the output is 1:1 with the source. out must be 16B aligned. */
static inline void conv8(uint32_t *out, const uint8_t *ys, const uint8_t *vs,
                         const uint16_t *sx, const uint16_t *uvx, int direct, int x)
{
    uint8_t ty[8] __attribute__((aligned(16)));
    uint8_t tv[8] __attribute__((aligned(16)));
    if (direct) {
        vst1_u8(ty, vld1_u8(ys + x));
        vst1_u8(tv, vld1_u8(vs + x));
    } else {
        for (int k = 0; k < 8; k++) ty[k] = ys[sx[k]];
        for (int k = 0; k < 4; k++) {
            tv[2 * k] = vs[uvx[2 * k]];
            tv[2 * k + 1] = vs[uvx[2 * k] + 1];
        }
    }
    int16x8_t y16 = vreinterpretq_s16_u16(vmovl_u8(vld1_u8(ty)));
    /* 1.164*(Y-16) = (Y-16) + 42/256*(Y-16): plain 298*(Y-16) overflows s16 */
    int16x8_t ys16 = vsubq_s16(y16, vdupq_n_s16(16));
    int16x8_t yp = vaddq_s16(ys16, vrshrq_n_s16(vmulq_n_s16(ys16, 42), 8));
    int16x8_t c16 = vreinterpretq_s16_u16(vmovl_u8(vld1_u8(tv)));
    int16x8x2_t vu = vuzpq_s16(c16, c16);  /* val[0] = V0 V1 V2 V3 ..., val[1] = U0 U1 ... */
    int16x8x2_t vz2 = vzipq_s16(vu.val[0], vu.val[0]); /* val[0] = V0 V0 V1 V1 V2 V2 V3 V3 */
    int16x8x2_t uz2 = vzipq_s16(vu.val[1], vu.val[1]);
    int16x8_t vv = vsubq_s16(vz2.val[0], vdupq_n_s16(128)); /* V per pixel */
    int16x8_t uu = vsubq_s16(uz2.val[0], vdupq_n_s16(128));
    int16x8_t r = vaddq_s16(yp, vrshrq_n_s16(vmulq_n_s16(vv, 204), 7)); /* 1.594 V */
    int16x8_t g = vsubq_s16(vsubq_s16(yp, vrshrq_n_s16(vmulq_n_s16(uu, 100), 8)),
                            vrshrq_n_s16(vmulq_n_s16(vv, 208), 8));
    int16x8_t b = vaddq_s16(yp, vrshrq_n_s16(vmulq_n_s16(uu, 258), 7)); /* 2.016 U */
    uint8x8x4_t o;
    o.val[0] = vqmovun_s16(b);
    o.val[1] = vqmovun_s16(g);
    o.val[2] = vqmovun_s16(r);
    o.val[3] = vdup_n_u8(0xff);
    vst4_u8((uint8_t *)out, o);
}
#endif

static inline uint32_t conv1(const uint8_t *ys, const uint8_t *vs, int sx, int ux)
{
    int yp = (298 * (ys[sx] - 16)) >> 8;
    int v = vs[ux] - 128, u = vs[ux + 1] - 128;
    int r = yp + ((408 * v) >> 8);
    int g = yp - ((100 * u + 208 * v) >> 8);
    int b = yp + ((516 * u) >> 8);
    if (r < 0) r = 0; else if (r > 255) r = 255;
    if (g < 0) g = 0; else if (g > 255) g = 255;
    if (b < 0) b = 0; else if (b > 255) b = 255;
    return 0xff000000u | (uint32_t)r << 16 | (uint32_t)g << 8 | (uint32_t)b;
}

void display_present_nv21(Display *d, const uint8_t *y, const uint8_t *vu,
                          int sw, int sh, int ystride)
{
    if (!d || !d->mem || !y || !vu) return;
    int vw = d->vw, vh = d->vh;
    if (vw <= 0 || vh <= 0 || sw <= 0 || sh <= 0) return;
    if (d->map_sw != sw || d->map_sh != sh || d->map_vw != vw || d->map_vh != vh) {
        for (int x = 0; x < vw; x++) {
            int s = (int)(((x + 0.5) * sw) / vw);
            if (s >= sw) s = sw - 1;
            d->sx[x] = (uint16_t)s;
            d->uvx[x] = (uint16_t)((s >> 1) << 1);
        }
        for (int yy = 0; yy < vh; yy++) {
            int s = (int)(((yy + 0.5) * sh) / vh);
            if (s >= sh) s = sh - 1;
            d->sy[yy] = (uint16_t)s;
        }
        d->map_sw = sw; d->map_sh = sh; d->map_vw = vw; d->map_vh = vh;
        d->bars_dirty = 1;
    }
    double p0 = prof_on ? prof_now() : 0;
    int next = d->pages > 1 ? (d->page + 1) % d->pages : 0;
    uint32_t *base = (uint32_t *)(d->mem + (size_t)next * (size_t)d->pageSize);
    if (d->bars_dirty) {
        for (int p = 0; p < d->pages; p++)
            memset(d->mem + (size_t)p * (size_t)d->pageSize, 0, (size_t)d->pageSize);
        d->bars_dirty = 0;
    }
    int direct = (sw == vw) ? 1 : 0;
    double cvt_t = 0, wr_t = 0;
    for (int y0 = 0; y0 < vh; y0 += 64) {
        int nb = vh - y0 < 64 ? vh - y0 : 64;
        double q0 = prof_on ? prof_now() : 0;
        for (int r = 0; r < nb; r++) {
            int sy = d->sy[y0 + r];
            const uint8_t *ys = y + (size_t)sy * (size_t)ystride;
            const uint8_t *vs = vu + (size_t)(sy >> 1) * (size_t)ystride;
            uint32_t *out = d->band[r];
            int x = 0;
#if defined(__ARM_NEON) || defined(__ARM_NEON__)
            for (; x + 8 <= vw; x += 8)
                conv8(out + x, ys, vs, d->sx + x, d->uvx + x, direct, x);
#endif
            for (; x < vw; x++)
                out[x] = conv1(ys, vs, d->sx[x], d->uvx[x]);
        }
        double q1 = prof_on ? prof_now() : 0;
        if (d->rot == ROT_90CCW) {
            for (int xx = 0; xx < vw; xx++) {
                uint32_t *dst = base + (size_t)(d->fbH - 1 - (d->vx + xx)) * (size_t)d->fbStride +
                                (size_t)(d->vy + y0);
                for (int r = 0; r < nb; r++) dst[r] = d->band[r][xx];
            }
        } else {
            for (int r = 0; r < nb; r++) {
                const uint32_t *s = d->band[r];
                uint32_t *dst = base + (size_t)(LOGH - 1 - (d->vy + y0 + r)) * (size_t)d->fbStride + d->vx;
                for (int xx = 0; xx < vw; xx++) dst[vw - 1 - xx] = s[xx];
            }
        }
        if (prof_on) { cvt_t += q1 - q0; wr_t += prof_now() - q1; }
    }
    if (d->pages > 1) {
        d->v.yoffset = (unsigned)(next * d->fbH);
        ioctl(d->fd, FBIOPAN_DISPLAY, &d->v);
    }
    d->page = next;
    if (prof_on) { prof_t_compose += cvt_t; prof_t_blit += wr_t; prof_t_sws += prof_now() - p0; }
}

void display_blank(Display *d)
{
    if (d->mem) memset(d->mem, 0, d->memlen);
    d->v.yoffset = 0;
    ioctl(d->fd, FBIOPAN_DISPLAY, &d->v);
    d->page = 0;
}

void display_emergency_blank(void)
{
    Display *d = g_disp;
    if (!d || !d->mem) return;
    memset(d->mem, 0, d->memlen);
    d->v.yoffset = 0;
    ioctl(d->fd, FBIOPAN_DISPLAY, &d->v);
}

void display_close(Display *d)
{
    if (!d) return;
    display_blank(d);
    g_disp = NULL;
    free(d->frame);
    free(d->stage);
    free(d->osd.px);
    if (d->mem) munmap(d->mem, d->memlen);
    close(d->fd);
    free(d);
}
