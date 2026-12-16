#ifndef FV_PICO_BUTTONS_H
#define FV_PICO_BUTTONS_H
#include "device_ui.h"

void fv_pico_buttons_init(void);
/* Returns a physical direction/Select/Back, or zero when there is no event.
 * A changed generation requires a stable release before the next press.
 * Wheel entry enables accelerating repeats for a lone Up or Down press. */
fv_ui_key fv_pico_buttons_poll(uint32_t generation, bool repeat_wheels);
/* Discard a hold when the initial event was consumed before reaching the UI. */
void fv_pico_buttons_stop_repeat(void);
#if FV_DEBUG_BUTTONS
/* Bit/array order: Up, Left, Down, Right, Select, Back. Core 0 only. */
typedef struct {
    unsigned raw_pressed, stable_pressed;
    uint32_t presses[6];
} fv_button_diagnostics;
fv_button_diagnostics fv_pico_buttons_diagnostics(void);
#endif
#endif
