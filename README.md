# Smart-Workspace-Access-Environmental-Monitoring-Station-CSE-331-
A dual-MCU desktop security &amp; environmental node (RP2040 + ESP32) featuring mmWave presence-based auto-lock, contactless RFID PC unlocking, live OLED telemetry, and Telegram alerts.
Used Arduino IDE to push code to microcontrollers
Components used:
1. Microcontrollers:
  Raspberry Pi Pico / Pico H (RP2040): Primary MCU handling sensors, OLED, buzzer, state machine logic, and USB HID keyboard emulation.
  ESP32 DevKit V1: Dedicated Wi-Fi coprocessor/gateway for phone push notifications (Telegram / ntfy.sh) over a 3.3V UART bridge.
2. Sensors & Access: 
  HLK-LD2410C (24GHz mmWave Radar): 5m detection range with 2.54mm breadboard headers for continuous presence and micro-movement/breathing detection.
  Standard Blue MFRC522 Kit (13.56 MHz RFID/NFC): Single-row 8-pin layout with card and key tag for contactless PC unlocking.
  DHT11 Module (3-Pin): Reads room temperature  and relative humidity.
  MQ-135 (or MP-135 MEMS): Analog air quality sensor powered via 5V VBUS, outputting analog voltage to the Pico ADC (via a 10 Ohm/20 Ohm voltage divider)\
3. Display, Audio & Visual Indicators:
  0.96" I2C OLED Display(SSD1306): Live local display for telemetry and lock status.
  5V Active Buzzer (2-pin): Audio feedback for RFID scan confirmations, warnings, and auto-lock countdowns.
  Status LED:  visual indicators for lock status and air/temperature warnings (with current-limiting resistors).
  
