/* audio_a30.c -- sound for minifin-player on the Miyoo A30 through SDL2's
 * ALSA backend. The rest of the player still asks for s16 stereo at a rate
 * it gets back from aout_rate() and resamples to it.
 *
 * Copyright (C) 2026 Zaki. GPL-2.0-or-later. */
#include "audio.h"

#include <SDL.h>
#include <stdint.h>
#include <stdlib.h>
#include <unistd.h>

#include "log.h"

struct AOut {
    SDL_AudioDeviceID dev;
    int rate;
    double latency; /* the device buffer after SDL's queue, seconds */
    Uint32 target;  /* bytes SDL may hold before write blocks */
};

AOut *aout_open(int rate)
{
    AOut *a = calloc(1, sizeof *a);
    SDL_AudioSpec want, have;
    if (!a) return NULL;
    if (SDL_InitSubSystem(SDL_INIT_AUDIO) != 0) {
        plog("audio: SDL_InitSubSystem: %s", SDL_GetError());
        free(a);
        return NULL;
    }
    SDL_zero(want);
    want.freq = rate;
    want.format = AUDIO_S16SYS;
    want.channels = 2;
    want.samples = 1024;
    want.callback = NULL;
    a->dev = SDL_OpenAudioDevice(NULL, 0, &want, &have, SDL_AUDIO_ALLOW_FREQUENCY_CHANGE);
    if (!a->dev) {
        plog("audio: SDL_OpenAudioDevice: %s", SDL_GetError());
        SDL_QuitSubSystem(SDL_INIT_AUDIO);
        free(a);
        return NULL;
    }
    if (have.format != AUDIO_S16SYS || have.channels != 2) {
        plog("audio: device gave format %u, %u channels", (unsigned)have.format, (unsigned)have.channels);
        SDL_CloseAudioDevice(a->dev);
        SDL_QuitSubSystem(SDL_INIT_AUDIO);
        free(a);
        return NULL;
    }
    a->rate = have.freq > 0 ? have.freq : rate;
    a->latency = 0.03; /* SDL's own buffer, on top of the queue */
    a->target = (Uint32)(a->rate / 10) * 4; /* about 100 ms of sound */
    if (a->target < 8192) a->target = 8192;
    SDL_PauseAudioDevice(a->dev, 0);
    plog("audio: SDL %s, %d Hz, %u-frame buffer", SDL_GetCurrentAudioDriver(), a->rate, (unsigned)have.samples);
    return a;
}

int aout_rate(const AOut *a) { return a->rate; }

int aout_write(AOut *a, const int16_t *pcm, int frames)
{
    if (!a || !a->dev) return -1;
    if (SDL_QueueAudio(a->dev, pcm, (Uint32)frames * 4) != 0) {
        plog("audio: SDL_QueueAudio: %s", SDL_GetError());
        return -1;
    }
    /* Keep about 100 ms queued; the player writes 1024-frame pieces and
     * checks pause/quit between them, so this is never a long block. */
    while (SDL_GetQueuedAudioSize(a->dev) > a->target) usleep(2000);
    return 0;
}

double aout_queued(AOut *a)
{
    if (!a || !a->dev) return 0;
    return (double)SDL_GetQueuedAudioSize(a->dev) / (a->rate * 4.0) + a->latency;
}

void aout_close(AOut *a)
{
    if (!a) return;
    if (a->dev) SDL_CloseAudioDevice(a->dev);
    SDL_QuitSubSystem(SDL_INIT_AUDIO);
    free(a);
}
