/**
 * ESP32-CAM Drowsiness Detection System - Firmware
 * 
 * Hardware Pins Used:
 * - Camera: OV2640 (Standard AI-Thinker Pinout)
 * - Green LED: GPIO 12 (Driver alert/active)
 * - Orange LED: GPIO 13 (Driver distracted/warning)
 * - Red LED: GPIO 14 (Driver drowsy/sleeping)
 * - Buzzer: GPIO 15 (Audible alarm)
 * - Relay: GPIO 2 (Ignition cut-off - connect to NC for fail-safe)
 * 
 * Board: ESP32 Wrover Module (or AI Thinker ESP32-CAM)
 * PSRAM: Enabled
 */

#include "esp_camera.h"
#include <WiFi.h>
#include "esp_http_server.h"
#include <ArduinoJson.h>

// ==========================================
// USER CONFIGURATION - CHANGE AS NEEDED
// ==========================================
const char* ssid = "ProjWifi";
const char* password = "Un.Breakable#47";

// ==========================================
// PIN DEFINITIONS
// ==========================================
#define LED_GREEN  12
#define LED_ORANGE 13
#define LED_RED    14
#define BUZZER     15
#define RELAY      2   // Onboard Blue LED is also on GPIO 2

// AI-Thinker Camera Pin Model
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27
#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

// Global state variables
bool state_green = false;
bool state_orange = false;
bool state_red = false;
bool state_buzzer = false;
bool state_relay = false; // False = Ignition ON (NC contact closed), True = Ignition OFF (Relay energized, contact open)

// Separate server handles for Control and Stream
httpd_handle_t camera_httpd = NULL;
httpd_handle_t stream_httpd = NULL;

// Stream definitions
#define PART_BOUNDARY "123456789000000000000987654321"
static const char* _STREAM_CONTENT_TYPE = "multipart/x-mixed-replace;boundary=" PART_BOUNDARY;
static const char* _STREAM_BOUNDARY = "\r\n--" PART_BOUNDARY "\r\n";
static const char* _STREAM_PART = "Content-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n";

// ==========================================
// ASYNCHRONOUS HTTP HANDLERS
// ==========================================

// GET /stream (Runs on Port 81 Server Task)
esp_err_t stream_handler(httpd_req_t *req) {
  camera_fb_t * fb = NULL;
  esp_err_t res = ESP_OK;
  size_t _jpg_buf_len = 0;
  uint8_t * _jpg_buf = NULL;
  char * part_buf[64];

  res = httpd_resp_set_type(req, _STREAM_CONTENT_TYPE);
  if (res != ESP_OK) {
    return res;
  }

  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");

  Serial.println("[STREAM] Client connected to video stream on port 81.");

  while (true) {
    fb = esp_camera_fb_get();
    if (!fb) {
      Serial.println("[CAMERA] Camera capture failed");
      res = ESP_FAIL;
    } else {
      if (fb->format != PIXFORMAT_JPEG) {
        bool jpeg_converted = frame2jpg(fb, 80, &_jpg_buf, &_jpg_buf_len);
        esp_camera_fb_return(fb);
        fb = NULL;
        if (!jpeg_converted) {
          Serial.println("[CAMERA] JPEG compression failed");
          res = ESP_FAIL;
        }
      } else {
        _jpg_buf_len = fb->len;
        _jpg_buf = fb->buf;
      }
    }

    if (res == ESP_OK) {
      size_t hlen = snprintf((char *)part_buf, 64, _STREAM_PART, _jpg_buf_len);
      res = httpd_resp_send_chunk(req, (const char *)part_buf, hlen);
    }
    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(req, (const char *)_jpg_buf, _jpg_buf_len);
    }
    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(req, _STREAM_BOUNDARY, strlen(_STREAM_BOUNDARY));
    }

    if (fb) {
      esp_camera_fb_return(fb);
      fb = NULL;
      _jpg_buf = NULL;
    } else if (_jpg_buf) {
      free(_jpg_buf);
      _jpg_buf = NULL;
    }

    if (res != ESP_OK) {
      break;
    }

    // Yield control to FreeRTOS to let other tasks process
    delay(10);
  }

  Serial.println("[STREAM] Client disconnected from video stream.");
  return res;
}

// GET /control (Runs on Port 80 Server Task)
esp_err_t control_handler(httpd_req_t *req) {
  // CORS Preflight handling
  if (req->method == HTTP_OPTIONS) {
    httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Methods", "GET, POST, OPTIONS");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Headers", "Content-Type");
    httpd_resp_send(req, NULL, 0);
    return ESP_OK;
  }

  char buf[128];
  char value[32];

  if (httpd_req_get_url_query_str(req, buf, sizeof(buf)) == ESP_OK) {
    if (httpd_query_key_value(buf, "green", value, sizeof(value)) == ESP_OK) {
      state_green = (strcmp(value, "1") == 0);
      digitalWrite(LED_GREEN, state_green ? HIGH : LOW);
    }
    
    if (httpd_query_key_value(buf, "orange", value, sizeof(value)) == ESP_OK) {
      state_orange = (strcmp(value, "1") == 0);
      digitalWrite(LED_ORANGE, state_orange ? HIGH : LOW);
    }
    
    if (httpd_query_key_value(buf, "red", value, sizeof(value)) == ESP_OK) {
      state_red = (strcmp(value, "1") == 0);
      digitalWrite(LED_RED, state_red ? HIGH : LOW);
    }
    
    if (httpd_query_key_value(buf, "buzzer", value, sizeof(value)) == ESP_OK) {
      state_buzzer = (strcmp(value, "1") == 0);
      digitalWrite(BUZZER, state_buzzer ? HIGH : LOW);
    }
    
    if (httpd_query_key_value(buf, "relay", value, sizeof(value)) == ESP_OK) {
      state_relay = (strcmp(value, "1") == 0);
      digitalWrite(RELAY, state_relay ? HIGH : LOW);
    }
  }

  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");

  StaticJsonDocument<200> doc;
  doc["status"] = "success";
  doc["green"] = state_green;
  doc["orange"] = state_orange;
  doc["red"] = state_red;
  doc["buzzer"] = state_buzzer;
  doc["relay"] = state_relay;

  String response;
  serializeJson(doc, response);
  httpd_resp_send(req, response.c_str(), response.length());

  Serial.printf("[CONTROL] Updated states - G:%d, O:%d, R:%d, B:%d, Relay:%d\n", 
                state_green, state_orange, state_red, state_buzzer, state_relay);

  return ESP_OK;
}

// GET /status (Runs on Port 80 Server Task)
esp_err_t status_handler(httpd_req_t *req) {
  if (req->method == HTTP_OPTIONS) {
    httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Methods", "GET, POST, OPTIONS");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Headers", "Content-Type");
    httpd_resp_send(req, NULL, 0);
    return ESP_OK;
  }

  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");

  StaticJsonDocument<200> doc;
  doc["green"] = state_green;
  doc["orange"] = state_orange;
  doc["red"] = state_red;
  doc["buzzer"] = state_buzzer;
  doc["relay"] = state_relay;
  doc["ip"] = WiFi.localIP().toString();
  doc["signal_strength"] = WiFi.RSSI();

  String response;
  serializeJson(doc, response);
  httpd_resp_send(req, response.c_str(), response.length());

  return ESP_OK;
}

// GET / (Root) (Runs on Port 80 Server Task)
esp_err_t root_handler(httpd_req_t *req) {
  httpd_resp_set_type(req, "text/html");
  
  String html = "<!DOCTYPE html><html><head><title>ESP32-CAM Drowsiness Node</title>";
  html += "<style>body{font-family:sans-serif;background:#1e1e24;color:#f0f0f5;text-align:center;padding:50px;}";
  html += ".card{background:#2a2a35;padding:30px;border-radius:15px;display:inline-block;box-shadow:0 8px 16px rgba(0,0,0,0.3);}";
  html += "h1{color:#ff5e62;} p{font-size:1.1rem;color:#a0a0b0;} .btn{background:#3b82f6;border:none;padding:10px 20px;";
  html += "border-radius:5px;color:white;cursor:pointer;text-decoration:none;font-weight:bold;margin:10px;}";
  html += ".btn:hover{background:#2563eb;}</style></head><body>";
  html += "<div class='card'><h1>ESP32-CAM Drowsiness Detection Node (Dual-Server Async)</h1>";
  html += "<p>IP Address: " + WiFi.localIP().toString() + "</p>";
  html += "<p>Control Port: 80 | Stream Port: 81</p>";
  html += "<a href='http://" + WiFi.localIP().toString() + ":81/stream' target='_blank' class='btn'>View Stream (Port 81)</a>";
  html += "<a href='/status' target='_blank' class='btn'>Get Status (Port 80)</a>";
  html += "</div></body></html>";
  
  httpd_resp_send(req, html.c_str(), html.length());
  return ESP_OK;
}

// ==========================================
// SERVER INITIALIZATION
// ==========================================
void startCameraServer() {
  // 1. Configure the Control and Status Server on Port 80
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 80;
  config.ctrl_port = 32768; // Control port
  config.stack_size = 4096; 

  // Registers URIs for Port 80
  httpd_uri_t root_uri = { .uri = "/", .method = HTTP_GET, .handler = root_handler, .user_ctx = NULL };
  httpd_uri_t control_uri = { .uri = "/control", .method = HTTP_GET, .handler = control_handler, .user_ctx = NULL };
  httpd_uri_t control_options = { .uri = "/control", .method = HTTP_OPTIONS, .handler = control_handler, .user_ctx = NULL };
  httpd_uri_t status_uri = { .uri = "/status", .method = HTTP_GET, .handler = status_handler, .user_ctx = NULL };
  httpd_uri_t status_options = { .uri = "/status", .method = HTTP_OPTIONS, .handler = status_handler, .user_ctx = NULL };

  Serial.println("[SERVER] Starting Control Server on port 80...");
  if (httpd_start(&camera_httpd, &config) == ESP_OK) {
    httpd_register_uri_handler(camera_httpd, &root_uri);
    httpd_register_uri_handler(camera_httpd, &control_uri);
    httpd_register_uri_handler(camera_httpd, &control_options);
    httpd_register_uri_handler(camera_httpd, &status_uri);
    httpd_register_uri_handler(camera_httpd, &status_options);
    Serial.println("[SERVER] Port 80 Control Server started successfully.");
  } else {
    Serial.println("[SERVER] Failed to start Port 80 Control Server!");
  }

  // 2. Configure the Video Stream Server on Port 81
  config.server_port = 81;
  config.ctrl_port = 32769; // Control port for second server
  config.stack_size = 8192; // Higher stack for video frame buffer streaming

  httpd_uri_t stream_uri = { .uri = "/stream", .method = HTTP_GET, .handler = stream_handler, .user_ctx = NULL };

  Serial.println("[SERVER] Starting Video Stream Server on port 81...");
  if (httpd_start(&stream_httpd, &config) == ESP_OK) {
    httpd_register_uri_handler(stream_httpd, &stream_uri);
    Serial.println("[SERVER] Port 81 Video Stream Server started successfully.");
  } else {
    Serial.println("[SERVER] Failed to start Port 81 Video Stream Server!");
  }
}

// ==========================================
// SETUP AND MAIN LOOP
// ==========================================
void setup() {
  // Initialize Serial
  Serial.begin(115200);
  Serial.setDebugOutput(true);
  Serial.println("\n--- ESP32-CAM Drowsiness System Initializing ---");

  // Initialize Pin Outputs
  Serial.println("[SETUP] Initializing Pin Outputs...");
  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_ORANGE, OUTPUT);
  pinMode(LED_RED, OUTPUT);
  pinMode(BUZZER, OUTPUT);
  pinMode(RELAY, OUTPUT);

  // Set default startup state
  digitalWrite(LED_GREEN, LOW);
  digitalWrite(LED_ORANGE, LOW);
  digitalWrite(LED_RED, LOW);
  digitalWrite(BUZZER, LOW);
  digitalWrite(RELAY, LOW); 
  Serial.println("[SETUP] Pins configured to default states.");

  // Configure Camera
  Serial.println("[SETUP] Configuring camera structure...");
  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 10000000; // 10MHz (Stable camera clock rate)
  config.pixel_format = PIXFORMAT_JPEG;
  
  // Choose frame size and quality based on PSRAM
  bool psram_ok = psramFound();
  Serial.printf("[SETUP] Checking PSRAM: %s\n", psram_ok ? "DETECTED" : "NOT FOUND");
  
  config.frame_size = FRAMESIZE_VGA; 
  config.jpeg_quality = 12;          
  config.fb_count = 1;               

  // Camera init
  Serial.println("[SETUP] Initializing OV2640 camera module...");
  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("[CAMERA] Camera init failed with error 0x%x\n", err);
    // Flash LEDs to indicate camera error
    for (int i = 0; i < 5; i++) {
      digitalWrite(LED_RED, HIGH);
      delay(200);
      digitalWrite(LED_RED, LOW);
      delay(200);
    }
    return;
  }

  // Optimize camera parameters for face detection
  sensor_t * s = esp_camera_sensor_get();
  s->set_brightness(s, 1);     // Increase slightly for dark car interiors
  s->set_contrast(s, 1);
  s->set_saturation(s, 0);     // Grayscale/low saturation helps processing
  s->set_vflip(s, 1);          // Flip vertically if mounted upside down (adjust as needed)
  s->set_hmirror(s, 1);        // Mirror horizontally (adjust as needed)

  Serial.println("[CAMERA] Camera init successful.");

  // Connect to Wi-Fi safely
  Serial.println("[SETUP] Configuring Wi-Fi mode...");
  WiFi.disconnect(true); // Clear previous connections
  delay(100);
  WiFi.mode(WIFI_STA);
  delay(100);
  
  Serial.print("[WIFI] Connecting to SSID: ");
  Serial.println(ssid);
  WiFi.begin(ssid, password);
  
  int connAttempts = 0;
  bool toggle = false;
  while (WiFi.status() != WL_CONNECTED && connAttempts < 30) {
    delay(500);
    Serial.print(".");
    // Blink green LED while connecting
    toggle = !toggle;
    digitalWrite(LED_GREEN, toggle ? HIGH : LOW);
    connAttempts++;
  }
  
  if (WiFi.status() == WL_CONNECTED) {
    digitalWrite(LED_GREEN, HIGH); // Steady green on success
    Serial.println("\n[WIFI] Connected!");
    Serial.print("[WIFI] IP Address: ");
    Serial.println(WiFi.localIP());
  } else {
    digitalWrite(LED_GREEN, LOW);
    digitalWrite(LED_RED, HIGH); // Steady red on failure
    Serial.println("\n[WIFI] Connection failed.");
  }

  // Start Asynchronous Dual HTTP servers
  startCameraServer();
  
  // Startup complete chirp
  digitalWrite(BUZZER, HIGH);
  delay(100);
  digitalWrite(BUZZER, LOW);
  delay(100);
  digitalWrite(BUZZER, HIGH);
  delay(100);
  digitalWrite(BUZZER, LOW);
  
  digitalWrite(LED_GREEN, LOW);
}

void loop() {
  // FreeRTOS handles the http server in the background task.
  // We only need to handle Wi-Fi auto-reconnection here.
  static unsigned long lastWiFiCheck = 0;
  if (millis() - lastWiFiCheck > 10000) {
    lastWiFiCheck = millis();
    if (WiFi.status() != WL_CONNECTED) {
      Serial.println("[WIFI] Connection lost. Reconnecting...");
      WiFi.reconnect();
    }
  }
  
  delay(100); // Sleep loop task to free up CPU cycles
}
