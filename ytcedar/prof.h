/* prof.h -- stage timing for ytcedar's per-frame CPU path (YTCEDAR_PROF=1). */
#ifndef PROF_H
#define PROF_H
#include <time.h>

static inline double prof_now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

extern int prof_on;
extern int prof_recv;    /* frames decoded-received since last report */
extern int prof_frames;  /* frames presented since last report */
extern double prof_t_convert, prof_t_cvtfmt, prof_t_sws;
extern double prof_t_present, prof_t_compose, prof_t_blit;

void prof_init(void);
void prof_report(const char *where);
#endif
