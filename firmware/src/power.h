#pragma once
#include <Arduino.h>

// Main power: the push button powers the 5V buck, the ESP32 boots and closes the main
// relay at once, and the relay then keeps the whole robot powered (self-holding).
// Opening the relay switches everything off, the ESP32 included, so it happens only:
//   - after the Pi reports it has halted (PIN_PI_HALTED, dtoverlay=gpio-poweroff),
//   - or POWEROFF_TIMEOUT_MS after a shutdown was requested and no halt signal came,
//   - or immediately when the button is held for BUTTON_FORCE_OFF_MS.
// E-stop and a silent host only stop the motors (IBT-2 enable pins); they never cut power.
namespace power {

enum class Event { None, ButtonPress, ShutdownRequested };

void begin();                         // call first in setup(): closes the main relay
// Ask for a safe shutdown (host command, button, battery). Idempotent.
void requestShutdown(const char* reason);
// Undo a host-requested shutdown (the Pi failed to start shutting down). Ignored once the
// Pi has reported halted, or for button / halt-signal shutdowns.
void cancelShutdown();
// Call every loop. Returns an event for the host, if any (at most one per call).
Event poll();
bool shuttingDown();
const char* reason();
bool buttonPressed();
bool haltSignalWired();
// The Pi's "halted" line right now (wiring check: HIGH only once the Pi has shut down).
bool haltSignalHigh();
bool buttonWired();

}  // namespace power
