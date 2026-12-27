/* prof.c -- stage timing for ytcedar's per-frame CPU path (YTCEDAR_PROF=1). */
#include "prof.h"
#include <stdio.h>
#include <stdlib.h>

int prof_on;
int prof_recv;
int prof_frames;
double prof_t_convert, prof_t_cvtfmt, prof_t_sws;
double prof_t_present, prof_t_compose, prof_t_blit;

static int prof_inited;
void prof_init(void)
{
    if (prof_inited) return;
    prof_inited = 1;
    const char *e = getenv("YTCEDAR_PROF");
    prof_on = e && *e && *e != '0';
}

void prof_report(const char *where)
{
    if (!prof_inited) prof_init();
    if (prof_recv <= 0) return;
    double n = (double)prof_recv;
    fprintf(stderr, "PROF %s recv=%d presented=%d ms/recv: convert=%.2f (cvtfmt=%.2f sws=%.2f) present=%.2f (compose=%.2f blit=%.2f)\n",
            where, prof_recv, prof_frames,
            prof_t_convert * 1e3 / n, prof_t_cvtfmt * 1e3 / n, prof_t_sws * 1e3 / n,
            prof_t_present * 1e3 / n, prof_t_compose * 1e3 / n, prof_t_blit * 1e3 / n);
    prof_recv = prof_frames = 0;
    prof_t_convert = prof_t_cvtfmt = prof_t_sws = 0;
    prof_t_present = prof_t_compose = prof_t_blit = 0;
}
