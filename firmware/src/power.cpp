#include "power.h"
#include "config.h"

namespace {
bool shutdown = false;
const char* shutdownReason = "";
uint32_t shutdownAt = 0;

// Pi halted signal, debounced: it must stay active for a while before we trust it.
uint32_t haltSeenSince = 0;
bool haltConfirmed = false;
uint32_t haltConfirmedAt = 0;
constexpr uint32_t kHaltStableMs = 500;

// Button
bool buttonDown = false;
bool releasedSinceBoot = false;  // the press that powered the robot on must end first
uint32_t pressedAt = 0;
bool shutdownSentForPress = false;
constexpr uint32_t kDebounceMs = 40;
uint32_t buttonChangedAt = 0;
bool buttonRaw = false;

void setMainRelay(bool closed) {
  if (PIN_MAIN_RELAY < 0) return;
  const bool high = closed ^ RELAY_ACTIVE_LOW;  // the level that gives this state
  if (RELAY_OPEN_DRAIN && high) {
    pinMode(PIN_MAIN_RELAY, INPUT);  // let go: the module pulls IN up to its own supply
    return;
  }
  // Arduino-ESP32 3.x ignores digitalWrite on a pin that isn't an output yet, and
  // pinMode(OUTPUT) then starts it LOW. So write, make it an output, and write again:
  // the second write is the one that counts (the LOW in between lasts microseconds,
  // far too short for the relay to drop).
  const int level = high ? HIGH : LOW;
  digitalWrite(PIN_MAIN_RELAY, level);
  pinMode(PIN_MAIN_RELAY, OUTPUT);
  digitalWrite(PIN_MAIN_RELAY, level);
}

[[noreturn]] void cutPower() {
  Serial.println("{\"t\":\"power\",\"state\":\"off\"}");
  Serial.flush();
  delay(50);
  setMainRelay(false);
  // Power is gone in a few ms. If the button is still held (or the relay is bypassed),
  // stay here doing nothing rather than driving anything.
  for (;;) delay(1000);
}

bool readButton() {
  if (PIN_POWER_BUTTON < 0) return false;
  bool level = digitalRead(PIN_POWER_BUTTON) == HIGH;
  return BUTTON_ACTIVE_HIGH ? level : !level;
}
}  // namespace

namespace power {

void begin() {
  // Before anything else: hold the power on so the visitor can let go of the button.
  setMainRelay(true);
  if (PIN_PI_HALTED >= 0) pinMode(PIN_PI_HALTED, INPUT_PULLDOWN);  // unwired = "not halted"
  if (PIN_POWER_BUTTON >= 0) {
    pinMode(PIN_POWER_BUTTON, BUTTON_ACTIVE_HIGH ? INPUT_PULLDOWN : INPUT_PULLUP);
    buttonRaw = buttonDown = readButton();
  }
  releasedSinceBoot = !buttonDown;
}

void requestShutdown(const char* why) {
  if (shutdown) return;
  shutdown = true;
  shutdownReason = why;
  shutdownAt = millis();
}

void cancelShutdown() {
  if (!shutdown || haltConfirmed || strcmp(shutdownReason, "host") != 0) return;
  shutdown = false;
  shutdownReason = "";
}

bool shuttingDown() { return shutdown; }
const char* reason() { return shutdownReason; }
bool buttonPressed() { return buttonDown; }
bool haltSignalWired() { return PIN_PI_HALTED >= 0; }
bool haltSignalHigh() { return PIN_PI_HALTED >= 0 && digitalRead(PIN_PI_HALTED) == HIGH; }
bool buttonWired() { return PIN_POWER_BUTTON >= 0; }

Event poll() {
  const uint32_t now = millis();
  Event event = Event::None;

  // ---- Pi halted? (also catches "sudo poweroff" typed on the Pi by hand) ----------
  if (PIN_PI_HALTED >= 0 && !haltConfirmed) {
    if (digitalRead(PIN_PI_HALTED) == HIGH) {
      if (!haltSeenSince) haltSeenSince = now ? now : 1;
      if (now - haltSeenSince >= kHaltStableMs) {
        haltConfirmed = true;
        haltConfirmedAt = now;
        if (!shutdown) {
          requestShutdown("pi_halted");
          event = Event::ShutdownRequested;
        }
      }
    } else {
      haltSeenSince = 0;
    }
  }
  if (haltConfirmed && now - haltConfirmedAt >= POWEROFF_DELAY_MS) cutPower();
  if (shutdown && now - shutdownAt >= POWEROFF_TIMEOUT_MS) cutPower();  // Pi never confirmed

  // ---- Button ------------------------------------------------------------------
  if (PIN_POWER_BUTTON >= 0) {
    bool raw = readButton();
    if (raw != buttonRaw) {
      buttonRaw = raw;
      buttonChangedAt = now;
    }
    if (raw != buttonDown && now - buttonChangedAt >= kDebounceMs) {
      buttonDown = raw;
      if (buttonDown) {
        pressedAt = now;
        shutdownSentForPress = false;
      } else if (!releasedSinceBoot) {
        releasedSinceBoot = true;  // end of the power-on press: ignore it
      } else if (!shutdownSentForPress && now - pressedAt >= kDebounceMs && event == Event::None) {
        event = Event::ButtonPress;  // short press
      }
    }
    if (buttonDown && releasedSinceBoot) {
      uint32_t held = now - pressedAt;
      if (held >= BUTTON_FORCE_OFF_MS) cutPower();  // frozen system: hard off
      if (held >= BUTTON_SHUTDOWN_MS && !shutdownSentForPress) {
        shutdownSentForPress = true;
        if (!shutdown) {
          requestShutdown("button");
          if (event == Event::None) event = Event::ShutdownRequested;
        }
      }
    }
  }
  return event;
}

}  // namespace power
