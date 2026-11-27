// Bench test for the main relay: GPIO4 LOW for 3 s, HIGH for 3 s, forever.
// Nothing else runs. Build and flash with:  pio run -e relaytest -t upload
// (the normal firmware is env "base", which leaves this file out).
#include <Arduino.h>

static const int kPin = 4;

void setup() {
  Serial.begin(115200);
  pinMode(kPin, OUTPUT);
}

void loop() {
  digitalWrite(kPin, LOW);
  Serial.println("GPIO4 = LOW  (0V)");
  delay(3000);
  digitalWrite(kPin, HIGH);
  Serial.println("GPIO4 = HIGH (3.3V)");
  delay(3000);
}
