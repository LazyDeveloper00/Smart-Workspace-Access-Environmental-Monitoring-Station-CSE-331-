#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <Preferences.h>

// --- Native UART2 Pins on ESP32 HW-394 ---
#define RXD2 16
#define TXD2 17
#define ONBOARD_LED 2

Preferences prefs;
String wifiSsid = "";
String wifiPass = "";
String botToken = "";
String chatId   = "";

String urlEncode(const String& str) {
  String encoded = "";
  char c, code0, code1;
  for (unsigned int i = 0; i < str.length(); i++) {
    c = str.charAt(i);
    if (isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') {
      encoded += c;
    } else if (c == ' ') {
      encoded += "%20";
    } else {
      code1 = (c & 0xf) + '0';
      if ((c & 0xf) > 9) code1 = (c & 0xf) - 10 + 'A';
      c = (c >> 4) & 0xf;
      code0 = c + '0';
      if (c > 9) code0 = c - 10 + 'A';
      encoded += '%';
      encoded += code0;
      encoded += code1;
    }
  }
  return encoded;
}

void sendTelegramAlert(const String& title, const String& message) {
  if (botToken.length() < 10 || chatId.length() < 3) {
    Serial.println("[Telegram] Skipped: Bot Token or Chat ID not set.");
    return;
  }

  if (WiFi.status() != WL_CONNECTED) {
    connectToWiFi(false);
  }

  if (WiFi.status() == WL_CONNECTED) {
    WiFiClientSecure client;
    client.setInsecure();

    HTTPClient http;
    String fullText = title + "\n" + message;
    String url = "https://api.telegram.org/bot" + botToken +
                 "/sendMessage?chat_id=" + chatId +
                 "&text=" + urlEncode(fullText);

    if (http.begin(client, url)) {
      int httpCode = http.GET();
      Serial.printf("[Telegram] '%s' -> HTTP %d\n", title.c_str(), httpCode);
      http.end();

      digitalWrite(ONBOARD_LED, HIGH);
      delay(150);
      digitalWrite(ONBOARD_LED, LOW);
    } else {
      Serial.println("[Telegram] HTTPS connection failed.");
    }
  } else {
    Serial.println("[Telegram] Failed: No Wi-Fi connection.");
  }
}

void connectToWiFi(bool notifyOnConnect) {
  if (wifiSsid.length() == 0) {
    Serial.println("[WiFi] No SSID saved in flash yet. Waiting for Windows app...");
    return;
  }

  WiFi.disconnect(true);
  delay(200);
  WiFi.mode(WIFI_STA);
  WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());

  Serial.print("[WiFi] Connecting to " + wifiSsid);
  unsigned long startAttempt = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startAttempt < 12000) {
    delay(400);
    Serial.print(".");
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\n[WiFi] Connected! IP: " + WiFi.localIP().toString());
    Serial2.println("{\"esp\":\"ONLINE\"}");
    if (notifyOnConnect && botToken.length() > 10 && chatId.length() > 3) {
      sendTelegramAlert("✅ Smart Desk Wi-Fi Connected", "Connected to " + wifiSsid + " (" + WiFi.localIP().toString() + ")");
    }
  } else {
    Serial.println("\n[WiFi] Connection failed. Ensure 2.4GHz band & valid password.");
    Serial2.println("{\"esp\":\"WIFI_ERR\"}");
  }
}

void setup() {
  Serial.begin(115200);
  Serial2.begin(115200, SERIAL_8N1, RXD2, TXD2);

  pinMode(ONBOARD_LED, OUTPUT);
  digitalWrite(ONBOARD_LED, LOW);

  // Load saved Wi-Fi and Telegram credentials from NVS Flash
  prefs.begin("smartdesk", false);
  wifiSsid = prefs.getString("ssid", "");
  wifiPass = prefs.getString("wpass", "");
  botToken = prefs.getString("token", "");
  chatId   = prefs.getString("chat_id", "");

  connectToWiFi(true);
}

void loop() {
  if (Serial2.available()) {
    String raw = Serial2.readStringUntil('\n');
    raw.trim();
    if (raw.length() == 0) return;

    Serial.println("[Pico -> ESP32] " + raw);

    JsonDocument doc;
    if (deserializeJson(doc, raw)) {
      Serial.println("[JSON] Parse error");
      return;
    }

    const char* type = doc["type"];
    if (!type) return;

    // Update Wi-Fi SSID & Password from Windows GUI
    if (strcmp(type, "SET_WIFI") == 0) {
      String newSsid = doc["ssid"] | "";
      String newPass = doc["wpass"] | "";
      if (newSsid.length() > 0) {
        wifiSsid = newSsid;
        wifiPass = newPass;
        prefs.putString("ssid", wifiSsid);
        prefs.putString("wpass", wifiPass);
        Serial.println("[NVS] Saved new Wi-Fi credentials. Reconnecting...");
        connectToWiFi(true);
      }
      return;
    }

    // Update Telegram Bot Token & Chat ID from Windows GUI
    if (strcmp(type, "SET_TG") == 0) {
      String newToken = doc["token"] | "";
      String newChat  = doc["chat_id"] | "";
      if (newToken.length() > 10) {
        botToken = newToken;
        prefs.putString("token", botToken);
      }
      if (newChat.length() > 3) {
        chatId = newChat;
        prefs.putString("chat_id", chatId);
      }
      Serial.println("[NVS] Updated Telegram Token & Chat ID in flash.");
      Serial2.println("{\"tg_saved\":true}");
      return;
    }

    if (strcmp(type, "TEST_TG") == 0) {
      sendTelegramAlert("🔔 Smart Desk Test Alert", "Wi-Fi & Telegram notifications are working properly!");
      return;
    }

    String msg = doc["msg"] | "Event triggered";

    if (strcmp(type, "AUTH_ACCESS") == 0) {
      sendTelegramAlert("✅ Authorized PC Unlock", msg);
    } 
    else if (strcmp(type, "UNAUTH_UNLOCK") == 0) {
      sendTelegramAlert("🚨 SECURITY ALERT: Keyboard Unlock", msg);
    } 
    else if (strcmp(type, "FAILED_ACCESS") == 0) {
      sendTelegramAlert("⛔ Failed RFID Attempt", msg);
    } 
    else if (strcmp(type, "FIRE_SMOKE") == 0) {
      sendTelegramAlert("🔥 EMERGENCY: Fire or Smoke Detected!", msg);
    }
    else if (strcmp(type, "PC_LOCKED") == 0) {
      sendTelegramAlert("🔒 Workstation Locked", msg);
    }
  }
}