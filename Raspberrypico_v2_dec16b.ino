#include <Wire.h>
#include <SPI.h>
#include <LittleFS.h>
#include <ArduinoJson.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <MFRC522.h>
#include <DHT.h>
#include <Keyboard.h>

// --- Pin Definitions ---
#define ESP_TX_PIN      0
#define ESP_RX_PIN      1
#define OLED_SDA_PIN    2
#define OLED_SCL_PIN    3
#define RADAR_OUT_PIN   4   // Single digital OUT pin from HLK-LD2410C (HIGH = Present, LOW = Away)
#define LED_RED_PIN     10
#define BTN_PAGE_PIN    11
#define DHT_PIN         14
#define BUZZER_PIN      15
#define RFID_MISO_PIN   16
#define RFID_CS_PIN     17
#define RFID_SCK_PIN    18
#define RFID_MOSI_PIN   19
#define RFID_RST_PIN    20
#define MQ135_ADC_PIN   26

// --- Safety Thresholds ---
#define TEMP_FIRE_THRESHOLD   45.0   // Celsius
#define SMOKE_ADC_THRESHOLD   2200   // 12-bit ADC (0-4095)

// --- Hardware Objects (SSD1306 128x64 on Wire1) ---
Adafruit_SSD1306 display(128, 64, &Wire1, -1);
MFRC522 rfid(RFID_CS_PIN, RFID_RST_PIN);
DHT dht(DHT_PIN, DHT11);

// --- System State & Config ---
struct RfidUser {
  String uid;
  String name;
};

String winPassword = "";
int gracePeriodSec = 15;
RfidUser users[15];
int userCount = 0;

bool enrollMode = false;
String pendingEnrollName = "";

enum SystemState { STATE_UNLOCKED, STATE_COUNTDOWN, STATE_LOCKED, STATE_FIRE_ALARM };
SystemState currentState = STATE_UNLOCKED;

unsigned long absenceStartMs = 0;
unsigned long lastSensorReadMs = 0;
unsigned long lastOledDrawMs = 0;
unsigned long lastFireAlertMs = 0;

// Telemetry & Sensor Readings
float roomTemp = 0.0;
float roomHum  = 0.0;
int airRaw     = 0;
bool humanPresent = true;
int pcCpu = 0, pcRam = 0, pcGpu = 0;
int oledPage = 0; // 0 = Environment & Status, 1 = PC Telemetry

// Sensor Health Flags
bool okRadar = true, okRfid = false, okDht = false, okMq = true, okOled = false;

// --- LittleFS Persistence ---
void saveConfig() {
  JsonDocument doc;
  doc["pass"] = winPassword;
  doc["grace"] = gracePeriodSec;
  JsonArray arr = doc["users"].to<JsonArray>();
  for (int i = 0; i < userCount; i++) {
    JsonObject u = arr.add<JsonObject>();
    u["uid"] = users[i].uid;
    u["name"] = users[i].name;
  }
  File f = LittleFS.open("/config.json", "w");
  if (f) {
    serializeJson(doc, f);
    f.close();
  }
}

void loadConfig() {
  if (!LittleFS.exists("/config.json")) {
    saveConfig();
    return;
  }
  File f = LittleFS.open("/config.json", "r");
  if (!f) return;
  JsonDocument doc;
  if (!deserializeJson(doc, f)) {
    winPassword = doc["pass"] | "";
    gracePeriodSec = doc["grace"] | 15;
    userCount = 0;
    JsonArray arr = doc["users"].as<JsonArray>();
    for (JsonObject u : arr) {
      if (userCount < 15) {
        users[userCount].uid = u["uid"] | "";
        users[userCount].name = u["name"] | "User";
        userCount++;
      }
    }
  }
  f.close();
}

// --- Communication Helpers ---
void notifyEsp32(const String& type, const String& msg) {
  JsonDocument doc;
  doc["type"] = type;
  doc["msg"] = msg;
  serializeJson(doc, Serial1);
  Serial1.println();
}

void sendStatusToApp() {
  JsonDocument doc;
  doc["event"] = "STATUS";
  doc["grace"] = gracePeriodSec;
  JsonObject s = doc["sensors"].to<JsonObject>();
  s["radar"] = okRadar;
  s["rfid"]  = okRfid;
  s["dht11"] = okDht;
  s["mq135"] = okMq;
  s["oled"]  = okOled;

  JsonArray arr = doc["users"].to<JsonArray>();
  for (int i = 0; i < userCount; i++) {
    JsonObject u = arr.add<JsonObject>();
    u["uid"] = users[i].uid;
    u["name"] = users[i].name;
  }
  serializeJson(doc, Serial);
  Serial.println();
}

void beep(int ms, int count = 1) {
  for (int i = 0; i < count; i++) {
    digitalWrite(BUZZER_PIN, HIGH);
    delay(ms);
    digitalWrite(BUZZER_PIN, LOW);
    if (count > 1) delay(80);
  }
}

// --- USB HID Actions ---
void lockWorkstation() {
  if (currentState == STATE_LOCKED) return;
  Serial.println("{\"event\":\"AUTO_LOCK\"}");
  Keyboard.press(KEY_LEFT_GUI);
  Keyboard.press('l');
  delay(120);
  Keyboard.releaseAll();
  currentState = STATE_LOCKED;
  absenceStartMs = 0;
  notifyEsp32("PC_LOCKED", "No presence detected. Workstation locked automatically.");
}

void unlockWorkstation(const String& userName) {
  Serial.println("{\"event\":\"AUTH_UNLOCK\"}");

  // Wake lock screen curtain first, then wait for PIN/password box to focus
  Keyboard.write(' ');
  delay(650);

  if (winPassword.length() > 0) {
    Keyboard.print(winPassword);
    delay(120);
    Keyboard.write(KEY_RETURN);
  }

  currentState = STATE_UNLOCKED;
  absenceStartMs = 0;
  beep(100, 1);
  notifyEsp32("AUTH_ACCESS", "Workstation unlocked by " + userName + " via RFID.");
}

// --- App Serial Commands ---
void handleAppSerial() {
  if (!Serial.available()) return;
  String line = Serial.readStringUntil('\n');
  line.trim();
  if (line.length() == 0) return;

  JsonDocument doc;
  if (deserializeJson(doc, line)) return;
  const char* cmd = doc["cmd"];
  if (!cmd) return;

  if (strcmp(cmd, "GET_STATUS") == 0) {
    sendStatusToApp();
  } 
  else if (strcmp(cmd, "SYNC_LOCK") == 0) {
    bool isLocked = doc["locked"] | false;
    if (currentState != STATE_FIRE_ALARM) {
      currentState = isLocked ? STATE_LOCKED : STATE_UNLOCKED;
      absenceStartMs = 0;
    }
  }
  else if (strcmp(cmd, "SET_PASS") == 0) {
    winPassword = doc["pass"] | "";
    saveConfig();
  } 
  else if (strcmp(cmd, "SET_GRACE") == 0) {
    gracePeriodSec = constrain((int)(doc["sec"] | 15), 15, 300);
    saveConfig();
  } 
  else if (strcmp(cmd, "ENROLL_START") == 0) {
    pendingEnrollName = doc["name"] | "User";
    enrollMode = true;
  } 
  else if (strcmp(cmd, "DEL_RFID") == 0) {
    String targetUid = doc["uid"] | "";
    for (int i = 0; i < userCount; i++) {
      if (users[i].uid == targetUid) {
        for (int j = i; j < userCount - 1; j++) users[j] = users[j + 1];
        userCount--;
        saveConfig();
        break;
      }
    }
    sendStatusToApp();
  } 
  else if (strcmp(cmd, "TELEMETRY") == 0) {
    pcCpu = doc["cpu"] | 0;
    pcRam = doc["ram"] | 0;
    pcGpu = doc["gpu"] | 0;
  } 
  else if (strcmp(cmd, "TOGGLE_PAGE") == 0) {
    oledPage = 1 - oledPage;
  }
  else if (strcmp(cmd, "MANUAL_LOCK") == 0) {
    if (currentState != STATE_FIRE_ALARM && currentState != STATE_LOCKED) {
      currentState = STATE_LOCKED;
      absenceStartMs = 0;
      notifyEsp32("PC_LOCKED", "Workstation was locked manually via Windows.");
    }
  }
  else if (strcmp(cmd, "UNAUTH_KEY_UNLOCK") == 0) {
    if (currentState != STATE_FIRE_ALARM) {
      currentState = STATE_UNLOCKED;
      absenceStartMs = 0;
      digitalWrite(LED_RED_PIN, HIGH);
      beep(120, 2);
      digitalWrite(LED_RED_PIN, LOW);
      notifyEsp32("UNAUTH_UNLOCK", "Windows was unlocked directly via keyboard without RFID!");
    }
  }
  else if (strcmp(cmd, "SET_WIFI") == 0) {
    JsonDocument fwd;
    fwd["type"] = "SET_WIFI";
    fwd["ssid"] = doc["ssid"] | "";
    fwd["wpass"] = doc["wpass"] | "";
    serializeJson(fwd, Serial1);
    Serial1.println();
  }
  else if (strcmp(cmd, "SET_TG") == 0) {
    JsonDocument fwd;
    fwd["type"] = "SET_TG";
    fwd["token"] = doc["token"] | "";
    fwd["chat_id"] = doc["chat_id"] | "";
    serializeJson(fwd, Serial1);
    Serial1.println();
  }
  else if (strcmp(cmd, "TEST_TG") == 0) {
    notifyEsp32("TEST_TG", "Test requested from Windows app.");
  }
}

// --- RFID Card Processing ---
void checkRfid() {
  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) return;

  String uidStr = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) uidStr += "0";
    uidStr += String(rfid.uid.uidByte[i], HEX);
    if (i < rfid.uid.size - 1) uidStr += ":";
  }
  uidStr.toUpperCase();
  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();

  if (enrollMode) {
    enrollMode = false;
    bool updated = false;
    for (int i = 0; i < userCount; i++) {
      if (users[i].uid == uidStr) {
        users[i].name = pendingEnrollName;
        updated = true;
      }
    }
    if (!updated && userCount < 15) {
      users[userCount].uid = uidStr;
      users[userCount].name = pendingEnrollName;
      userCount++;
    }
    saveConfig();
    beep(80, 2);
    Serial.println("{\"event\":\"ENROLLED\"}");
    sendStatusToApp();
    return;
  }

  for (int i = 0; i < userCount; i++) {
    if (users[i].uid == uidStr) {
      unlockWorkstation(users[i].name);
      return;
    }
  }

  digitalWrite(LED_RED_PIN, HIGH);
  beep(200, 3);
  digitalWrite(LED_RED_PIN, LOW);
  notifyEsp32("FAILED_ACCESS", "Unregistered RFID card scanned (UID: " + uidStr + ")");
}

// --- OLED Renderer (SSD1306) ---
void drawOled() {
  if (!okOled) return;
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);

  if (currentState == STATE_FIRE_ALARM) {
    display.fillRect(0, 0, 128, 18, SSD1306_WHITE);
    display.setTextColor(SSD1306_BLACK);
    display.setTextSize(1);
    display.setCursor(14, 5);
    display.print("! FIRE / SMOKE !");
    display.setTextColor(SSD1306_WHITE);
    display.setCursor(0, 26);
    display.printf("Temp: %.1f C\n", roomTemp);
    display.printf("Air Raw: %d\n", airRaw);
    display.setCursor(0, 52);
    display.print("EVACUATE / CHECK DESK");
    display.display();
    return;
  }

  display.setTextSize(1);
  display.setCursor(0, 0);
  if (enrollMode) {
    display.print("SCAN NEW RFID CARD...");
  } else if (currentState == STATE_UNLOCKED) {
    display.print("STATUS: UNLOCKED");
  } else if (currentState == STATE_COUNTDOWN) {
    int rem = gracePeriodSec - ((millis() - absenceStartMs) / 1000);
    display.printf("LOCKING IN: %ds", max(0, rem));
  } else {
    display.print("STATUS: LOCKED");
  }
  display.drawLine(0, 11, 128, 11, SSD1306_WHITE);

  if (oledPage == 0) {
    display.setCursor(0, 17);
    display.printf("Temp : %.1f C\n", roomTemp);
    display.setCursor(0, 30);
    display.printf("Humid: %.0f %%\n", roomHum);
    display.setCursor(0, 43);
    display.printf("Air  : %s (%d)", airRaw > 1400 ? "POOR" : "GOOD", airRaw);
    display.setCursor(0, 55);
    display.printf("Radar: %s", humanPresent ? "PRESENT" : "AWAY");
  } else {
    display.setCursor(0, 17);
    display.printf("CPU Load : %d%%\n", pcCpu);
    display.setCursor(0, 30);
    display.printf("RAM Usage: %d%%\n", pcRam);
    display.setCursor(0, 43);
    display.printf("GPU Load : %d%%\n", pcGpu);
    display.setCursor(0, 55);
    display.print("[Btn: Switch Page]");
  }

  display.display();
}

void setup() {
  Serial.begin(115200);
  Serial1.setTX(ESP_TX_PIN);
  Serial1.setRX(ESP_RX_PIN);
  Serial1.begin(115200);

  pinMode(RADAR_OUT_PIN, INPUT);
  pinMode(LED_RED_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(BTN_PAGE_PIN, INPUT_PULLUP);
  analogReadResolution(12);

  LittleFS.begin();
  loadConfig();
  Keyboard.begin();

  // SSD1306 OLED Init on Wire1 (GPIO 2 / 3)
  Wire1.setSDA(OLED_SDA_PIN);
  Wire1.setSCL(OLED_SCL_PIN);
  Wire1.begin();
  okOled = display.begin(SSD1306_SWITCHCAPVCC, 0x3C);

  // MFRC522 RFID Init on SPI0
  SPI.setRX(RFID_MISO_PIN);
  SPI.setCS(RFID_CS_PIN);
  SPI.setSCK(RFID_SCK_PIN);
  SPI.setTX(RFID_MOSI_PIN);
  SPI.begin();
  rfid.PCD_Init();
  byte v = rfid.PCD_ReadRegister(rfid.VersionReg);
  okRfid = (v != 0x00 && v != 0xFF);

  // DHT11 Init
  dht.begin();

  // Initial Radar OUT pin state
  humanPresent = (digitalRead(RADAR_OUT_PIN) == HIGH);
  okRadar = true;

  beep(90, 1);
}

void loop() {
  handleAppSerial();
  checkRfid();

  // Forward ESP32 status messages back to Windows GUI
  if (Serial1.available()) {
    String espMsg = Serial1.readStringUntil('\n');
    espMsg.trim();
    if (espMsg.length() > 0) {
      Serial.println(espMsg);
    }
  }

  // OLED Page Toggle Button (GPIO 11 -> GND)
  static bool lastBtn = HIGH;
  bool btn = digitalRead(BTN_PAGE_PIN);
  if (lastBtn == HIGH && btn == LOW) {
    oledPage = 1 - oledPage;
    delay(180);
  }
  lastBtn = btn;

  // Read HLK-LD2410C Digital OUT Pin (HIGH = Yes, LOW = No)
  humanPresent = (digitalRead(RADAR_OUT_PIN) == HIGH);

  // Read Climate & Air Sensors every 2 seconds
  if (millis() - lastSensorReadMs > 2000) {
    lastSensorReadMs = millis();
    float t = dht.readTemperature();
    float h = dht.readHumidity();
    if (!isnan(t) && !isnan(h)) {
      roomTemp = t;
      roomHum = h;
      okDht = true;
    } else {
      okDht = false;
    }
    airRaw = analogRead(MQ135_ADC_PIN);
    okMq = (airRaw > 10 && airRaw < 4090);

    if (roomTemp >= TEMP_FIRE_THRESHOLD || airRaw >= SMOKE_ADC_THRESHOLD) {
      currentState = STATE_FIRE_ALARM;
      if (millis() - lastFireAlertMs > 30000) {
        lastFireAlertMs = millis();
        notifyEsp32("FIRE_SMOKE", "High Temp (" + String(roomTemp, 1) + "C) or Smoke (ADC " + String(airRaw) + ")!");
      }
    } else if (currentState == STATE_FIRE_ALARM) {
      currentState = STATE_UNLOCKED;
      digitalWrite(LED_RED_PIN, LOW);
      digitalWrite(BUZZER_PIN, LOW);
    }
  }

  if (currentState == STATE_FIRE_ALARM) {
    bool pulse = (millis() / 250) % 2 == 0;
    digitalWrite(LED_RED_PIN, pulse);
    digitalWrite(BUZZER_PIN, pulse);
  } 
  else if (currentState == STATE_UNLOCKED) {
    if (!humanPresent) {
      currentState = STATE_COUNTDOWN;
      absenceStartMs = millis();
    }
  } 
  else if (currentState == STATE_COUNTDOWN) {
    if (humanPresent) {
      currentState = STATE_UNLOCKED;
      absenceStartMs = 0;
    } else if ((millis() - absenceStartMs) >= (unsigned long)gracePeriodSec * 1000UL) {
      lockWorkstation();
    }
  }

  if (millis() - lastOledDrawMs > 400) {
    lastOledDrawMs = millis();
    drawOled();
  }
}