#!/usr/bin/env python3
"""Add SDL joystick/gamepad control to ffplay (A30 has no keyboard)."""
p = "/tmp/ffmpeg-3.2.18/ffplay.c"
s = open(p).read()

# 1. global handle
anchor = "static VideoState *cur_stream;\n"
if anchor not in s:
    # find another global to anchor on
    anchor = "static int exit_on_keydown;\n"
assert s.count(anchor) == 1, "anchor for globals"
s = s.replace(anchor, anchor + "static SDL_GameController *gamepad;\n")

# 2. init the controller subsystem
old = "    flags = SDL_INIT_VIDEO | SDL_INIT_AUDIO | SDL_INIT_TIMER;\n"
assert s.count(old) == 1
s = s.replace(old, "    flags = SDL_INIT_VIDEO | SDL_INIT_AUDIO | SDL_INIT_TIMER | SDL_INIT_GAMECONTROLLER;\n")

old = "    SDL_EventState(SDL_SYSWMEVENT, SDL_IGNORE);\n    SDL_EventState(SDL_USEREVENT, SDL_IGNORE);\n"
assert s.count(old) == 1
new = old + """    SDL_GameControllerEventState(SDL_ENABLE);
    {
        int nj;
        for (nj = 0; nj < SDL_NumJoysticks(); nj++) {
            av_log(NULL, AV_LOG_INFO, "A30: joystick %d: %s (controller: %d)\\n",
                   nj, SDL_JoystickNameForIndex(nj), SDL_IsGameController(nj));
            if (SDL_IsGameController(nj) && !gamepad) {
                gamepad = SDL_GameControllerOpen(nj);
                if (gamepad)
                    av_log(NULL, AV_LOG_INFO, "A30: gamepad opened: %s\\n", SDL_GameControllerName(gamepad));
            }
        }
        if (!gamepad)
            av_log(NULL, AV_LOG_WARNING, "A30: no game controller found\\n");
    }
"""
s = s.replace(old, new)

# 3. event handling for controller buttons
old = "        case SDL_KEYDOWN:\n            if (exit_on_keydown) {"
assert s.count(old) == 1
new = """        case SDL_CONTROLLERBUTTONDOWN:
            av_log(NULL, AV_LOG_INFO, "A30: gamepad button %d\\n", event.cbutton.button);
            if (exit_on_keydown) {
                do_exit(cur_stream);
                break;
            }
            switch (event.cbutton.button) {
            case SDL_CONTROLLER_BUTTON_B:
            case SDL_CONTROLLER_BUTTON_BACK:
                do_exit(cur_stream);
                break;
            case SDL_CONTROLLER_BUTTON_A:
            case SDL_CONTROLLER_BUTTON_START:
                toggle_pause(cur_stream);
                break;
            case SDL_CONTROLLER_BUTTON_X:
                update_volume(cur_stream, 1, SDL_VOLUME_STEP);
                break;
            case SDL_CONTROLLER_BUTTON_Y:
                update_volume(cur_stream, -1, SDL_VOLUME_STEP);
                break;
            case SDL_CONTROLLER_BUTTON_DPAD_LEFT:
            case SDL_CONTROLLER_BUTTON_LEFTSHOULDER:
                incr = -10.0;
                goto ctl_seek;
            case SDL_CONTROLLER_BUTTON_DPAD_RIGHT:
            case SDL_CONTROLLER_BUTTON_RIGHTSHOULDER:
                incr = 10.0;
            ctl_seek:
                pos = get_master_clock(cur_stream);
                if (isnan(pos))
                    pos = (double)cur_stream->seek_pos / AV_TIME_BASE;
                pos += incr;
                if (cur_stream->ic->start_time != AV_NOPTS_VALUE && pos < cur_stream->ic->start_time / (double)AV_TIME_BASE)
                    pos = cur_stream->ic->start_time / (double)AV_TIME_BASE;
                stream_seek(cur_stream, (int64_t)(pos * AV_TIME_BASE), (int64_t)(incr * AV_TIME_BASE), 0);
                break;
            default:
                break;
            }
            break;
""" + old
s = s.replace(old, new)

open(p, "w").write(s)
print("PATCH_FFJOY_OK")
