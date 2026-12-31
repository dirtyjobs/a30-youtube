/* Allwinner Cedar hardware H.264 decoder for the A30.
 * Copyright (C) 2026. GPL-2.0-or-later. */
#ifndef MINIFIN_VIDEO_CEDAR_H
#define MINIFIN_VIDEO_CEDAR_H

#include <libavcodec/avcodec.h>

#include "display.h"

typedef struct CedarDec CedarDec;

CedarDec *cedar_open(int width, int height);
/* Feed Annex B data. Complete access units are submitted internally. */
int cedar_send(CedarDec *d, const uint8_t *data, int len, int64_t pts);
/* 1 and *out set when a decoded frame is available. */
int cedar_receive(CedarDec *d, AVFrame **out);
/* Flush the remaining AU and decode to EOS. */
int cedar_drain(CedarDec *d, AVFrame **out);
int64_t cedar_pts(const AVFrame *f);
int cedar_convert(CedarDec *d, const AVFrame *f, Display *disp);
/* Release the picture held by cedar_receive without drawing it. */
void cedar_discard(CedarDec *d);
void cedar_flush(CedarDec *d);
void cedar_close(CedarDec *d);
/* Diagnostics: decoder queue state, one line into buf. */
int cedar_state(CedarDec *d, char *buf, int n);

#endif
