import cv2
import numpy as np
import time
import threading
import requests
import json
import os
import asyncio
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

# Try to import mediapipe for advanced eye aspect ratio (EAR) tracking
try:
    import mediapipe as mp
    HAS_MEDIAPIPE = True
    print("[BACKEND] MediaPipe is available. Using advanced facial landmark tracking.")
except ImportError:
    HAS_MEDIAPIPE = False
    print("[BACKEND] MediaPipe not found. Falling back to OpenCV Haar Cascades.")

app = FastAPI(title="ESP32-CAM Drowsiness Detector Backend")

# Enable CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==========================================
# SYSTEM STATE & CONFIGURATION
# ==========================================
# Change this to your ESP32-CAM's IP address
CONFIG = {
    "esp32_ip": "192.168.200.157",  
    "ear_threshold": 0.22,         # Eye Aspect Ratio threshold (Mediapipe)
    "closed_frames_threshold": 3,   # Number of consecutive frames eyes must be closed to start warning (Haar)
    "warning_time_limit": 1.0,     # Time (s) before orange warning turns on
    "danger_time_limit": 2.5,      # Time (s) before red warning + buzzer + relay turns on
    "sustained_awake_time": 2.0,   # Time (s) eyes must be open to auto-reset from warning/alarm
    "latch_alarm": True,           # If True, RED alarm requires manual reset or sustained wakefulness
    "detection_mode": "mediapipe" if HAS_MEDIAPIPE else "haarcascade",
}

STATE = {
    "current_ear": 0.0,
    "blink_count": 0,
    "eyes_closed": False,
    "eyes_closed_duration": 0.0,
    "alert_level": "GREEN",       # GREEN, ORANGE, RED
    "buzzer_active": False,
    "relay_active": False,         # True = Ignition OFF
    "fps": 0.0,
    "is_connected": False,
    "manual_override": False,
}

# Thread lock and exit event
lock = threading.Lock()
exit_event = threading.Event()
latest_processed_frame = None
active_websockets = []

# Load Haar Cascades for fallback
face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
eye_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_eye_tree_eyeglasses.xml')

# ==========================================
# MATH UTILITIES (MediaPipe EAR)
# ==========================================
def calculate_ear(eye_landmarks, landmarks, width, height):
    """
    Calculate Eye Aspect Ratio (EAR) based on vertical and horizontal eyelid distances.
    """
    # Convert landmarks to pixel coordinates
    coords = []
    for idx in eye_landmarks:
        lm = landmarks.landmark[idx]
        coords.append(np.array([lm.x * width, lm.y * height]))
    
    # Coordinates mapping:
    # 0: Left corner, 3: Right corner
    # 1, 2: Upper eyelid, 4, 5: Lower eyelid
    # Vertical distances
    d_v1 = np.linalg.norm(coords[1] - coords[5])
    d_v2 = np.linalg.norm(coords[2] - coords[4])
    # Horizontal distance
    d_h = np.linalg.norm(coords[0] - coords[3])
    
    # Calculate EAR
    ear = (d_v1 + d_v2) / (2.0 * d_h)
    return ear

# ==========================================
# ESP32-CAM HARDWARE CONTROL CHANNEL
# ==========================================
def update_esp32_hardware(green, orange, red, buzzer, relay):
    """
    Sends a HTTP request to control the physical pins on the ESP32-CAM.
    """
    ip = CONFIG["esp32_ip"]
    url = f"http://{ip}/control"
    params = {
        "green": "1" if green else "0",
        "orange": "1" if orange else "0",
        "red": "1" if red else "0",
        "buzzer": "1" if buzzer else "0",
        "relay": "1" if relay else "0"
    }
    try:
        # Short timeout to avoid blocking frame processing
        response = requests.get(url, params=params, timeout=0.8)
        if response.status_code == 200:
            return True
    except Exception as e:
        print(f"[HARDWARE ERROR] Failed to send control signals to ESP32: {e}")
    return False

# ==========================================
# CORE PROCESSING THREAD
# ==========================================
def stream_and_process():
    global latest_processed_frame, STATE
    
    print("[PROCESS] Stream processing thread started.")
    
    # Local states
    consecutive_closed_frames = 0
    eyes_closed_start_time = None
    eyes_open_start_time = None
    prev_ear = 0.30
    last_hardware_update = 0
    
    # Initialize MediaPipe if selected
    mp_face_mesh = None
    face_mesh = None
    if CONFIG["detection_mode"] == "mediapipe":
        mp_face_mesh = mp.solutions.face_mesh
        face_mesh = mp_face_mesh.FaceMesh(
            max_num_faces=1,
            refine_landmarks=True,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5
        )

    # Mediapipe Landmark Indices for EAR
    # Left eye: start/right_corner, top1, top2, end/left_corner, bottom2, bottom1
    LEFT_EYE_INDICES = [33, 160, 158, 133, 153, 144]
    RIGHT_EYE_INDICES = [362, 385, 387, 263, 373, 380]

    while not exit_event.is_set():
        ip = CONFIG["esp32_ip"]
        stream_url = f"http://{ip}:81/stream"
        
        print(f"[PROCESS] Connecting to ESP32-CAM stream at: {stream_url}")
        try:
            stream = requests.get(stream_url, stream=True, timeout=5)
            if stream.status_code != 200:
                raise Exception(f"Failed to open stream, status: {stream.status_code}")
            
            with lock:
                STATE["is_connected"] = True
            
            bytes_buffer = bytes()
            frame_count = 0
            start_time = time.time()
            
            # Read chunk-by-chunk from MJPEG multipart stream
            for chunk in stream.iter_content(chunk_size=1024):
                if exit_event.is_set():
                    break
                
                bytes_buffer += chunk
                
                # Find JPEG start and end points
                a = bytes_buffer.find(b'\xff\xd8')
                b = bytes_buffer.find(b'\xff\xd9')
                
                if a != -1 and b != -1:
                    jpg = bytes_buffer[a:b+2]
                    bytes_buffer = bytes_buffer[b+2:]
                    
                    # Decode image frame
                    raw_frame = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if raw_frame is None:
                        continue
                    
                    # Process frame
                    frame_count += 1
                    h, w, c = raw_frame.shape
                    processed_frame = raw_frame.copy()
                    
                    current_closed = False
                    current_ear = 0.0
                    
                    # 1. RUN DETECTION
                    if CONFIG["detection_mode"] == "mediapipe" and face_mesh is not None:
                        rgb_frame = cv2.cvtColor(raw_frame, cv2.COLOR_BGR2RGB)
                        results = face_mesh.process(rgb_frame)
                        
                        if results.multi_face_landmarks:
                            landmarks = results.multi_face_landmarks[0]
                            
                            # Calculate EAR for both eyes
                            ear_l = calculate_ear(LEFT_EYE_INDICES, landmarks, w, h)
                            ear_r = calculate_ear(RIGHT_EYE_INDICES, landmarks, w, h)
                            current_ear = (ear_l + ear_r) / 2.0
                            
                            # Draw eye landmarks
                            for idx in LEFT_EYE_INDICES + RIGHT_EYE_INDICES:
                                lm = landmarks.landmark[idx]
                                cx, cy = int(lm.x * w), int(lm.y * h)
                                cv2.circle(processed_frame, (cx, cy), 2, (0, 255, 255), -1)
                            
                            # Check eye status
                            if current_ear < CONFIG["ear_threshold"]:
                                current_closed = True
                            else:
                                current_closed = False
                                
                            # Blink detection
                            if prev_ear >= CONFIG["ear_threshold"] and current_ear < CONFIG["ear_threshold"]:
                                with lock:
                                    STATE["blink_count"] += 1
                            
                            prev_ear = current_ear
                        else:
                            # If no face is tracked, treat as no detection
                            current_closed = True
                            current_ear = 0.0
                    else:
                        # Fallback: Haar Cascades
                        gray = cv2.cvtColor(raw_frame, cv2.COLOR_BGR2GRAY)
                        faces = face_cascade.detectMultiScale(gray, 1.1, 5, minSize=(80, 80))
                        
                        if len(faces) > 0:
                            # Process primary face
                            (x, y, fw, fh) = faces[0]
                            cv2.rectangle(processed_frame, (x, y), (x + fw, y + fh), (255, 0, 0), 2)
                            
                            # ROI for eyes (upper half of face)
                            eye_roi_gray = gray[y:y + int(fh*0.65), x:x + fw]
                            eye_roi_color = processed_frame[y:y + int(fh*0.65), x:x + fw]
                            
                            eyes = eye_cascade.detectMultiScale(eye_roi_gray, 1.15, 4, minSize=(20, 20))
                            
                            for (ex, ey, ew, eh) in eyes:
                                cv2.rectangle(eye_roi_color, (ex, ey), (ex + ew, ey + eh), (0, 255, 0), 2)
                            
                            # If we detect less than 2 eyes, we increment consecutive closed frames
                            if len(eyes) < 2:
                                consecutive_closed_frames += 1
                            else:
                                consecutive_closed_frames = 0
                            
                            if consecutive_closed_frames >= CONFIG["closed_frames_threshold"]:
                                current_closed = True
                            else:
                                current_closed = False
                        else:
                            # Face not in view
                            current_closed = True
                    
                    # 2. RUN DROWSINESS STATE MACHINE
                    now = time.time()
                    
                    # Calculate FPS
                    elapsed = now - start_time
                    if elapsed >= 1.0:
                        with lock:
                            STATE["fps"] = round(frame_count / elapsed, 1)
                        frame_count = 0
                        start_time = now

                    # Manage eye-closed timer
                    if current_closed:
                        if eyes_closed_start_time is None:
                            eyes_closed_start_time = now
                        eyes_closed_duration = now - eyes_closed_start_time
                        eyes_open_start_time = None
                    else:
                        eyes_closed_duration = 0.0
                        eyes_closed_start_time = None
                        if eyes_open_start_time is None:
                            eyes_open_start_time = now

                    # State transitions
                    new_alert_level = STATE["alert_level"]
                    new_buzzer = STATE["buzzer_active"]
                    new_relay = STATE["relay_active"]
                    
                    if not STATE["manual_override"]:
                        if current_closed:
                            if eyes_closed_duration >= CONFIG["danger_time_limit"]:
                                new_alert_level = "RED"
                                new_buzzer = True
                                new_relay = True # Ignition CUT OFF
                            elif eyes_closed_duration >= CONFIG["warning_time_limit"]:
                                new_alert_level = "ORANGE"
                                new_buzzer = False
                                # Relay remains unchanged (unless already RED)
                            else:
                                # Short blink, keep GREEN
                                if STATE["alert_level"] != "RED" or not CONFIG["latch_alarm"]:
                                    new_alert_level = "GREEN"
                                    new_buzzer = False
                        else:
                            # Eyes are open. If we are in warning or alarm, check if driver has been awake
                            # for a sustained period before clearing the alarm (sustained_awake_time)
                            awake_duration = now - eyes_open_start_time if eyes_open_start_time else 0
                            
                            if awake_duration >= CONFIG["sustained_awake_time"]:
                                new_alert_level = "GREEN"
                                new_buzzer = False
                                new_relay = False # Turn ignition back ON
                            else:
                                # Retain alarm/warning until sustained wakefulness is proven
                                pass

                    # Determine physical pin targets based on state
                    green_led = (new_alert_level == "GREEN")
                    orange_led = (new_alert_level == "ORANGE")
                    red_led = (new_alert_level == "RED")

                    # Write states to global dictionary safely
                    with lock:
                        STATE["current_ear"] = round(current_ear, 3)
                        STATE["eyes_closed"] = current_closed
                        STATE["eyes_closed_duration"] = round(eyes_closed_duration, 1)
                        STATE["alert_level"] = new_alert_level
                        STATE["buzzer_active"] = new_buzzer
                        STATE["relay_active"] = new_relay

                    # 3. ACTUATE HARDWARE
                    # Update hardware if state changed or periodically (every 1.5 seconds) to handle network packet drops
                    state_changed = (green_led != (STATE["alert_level"] == "GREEN" and not orange_led and not red_led)) or \
                                    (orange_led != (STATE["alert_level"] == "ORANGE")) or \
                                    (red_led != (STATE["alert_level"] == "RED")) or \
                                    (new_buzzer != STATE["buzzer_active"]) or \
                                    (new_relay != STATE["relay_active"])
                    
                    if state_changed or (now - last_hardware_update > 1.5):
                        # Run async request in standard HTTP
                        success = update_esp32_hardware(green_led, orange_led, red_led, new_buzzer, new_relay)
                        if success:
                            last_hardware_update = now

                    # 4. DRAW HUD OVERLAYS FOR THE MJPEG FEED
                    # Draw alert bar
                    color_map = {
                        "GREEN": (46, 204, 113),  # Emerald Green
                        "ORANGE": (230, 126, 34), # Pumpkin Orange
                        "RED": (231, 76, 60)      # Alizarin Red
                    }
                    hud_color = color_map.get(new_alert_level, (255, 255, 255))
                    
                    # Top overlay header
                    cv2.rectangle(processed_frame, (0, 0), (w, 35), (20, 20, 20), -1)
                    cv2.putText(processed_frame, f"ALERT: {new_alert_level}", (15, 25), 
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, hud_color, 2)
                    
                    cv2.putText(processed_frame, f"FPS: {STATE['fps']}", (w - 110, 25), 
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1)

                    # Info overlay footer
                    cv2.rectangle(processed_frame, (0, h - 50), (w, h), (20, 20, 20), -1)
                    if CONFIG["detection_mode"] == "mediapipe":
                        cv2.putText(processed_frame, f"EAR: {STATE['current_ear']:.2f} / {CONFIG['ear_threshold']}", (15, h - 20), 
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
                    else:
                        cv2.putText(processed_frame, "Mode: OpenCV Haar Cascades", (15, h - 20), 
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
                                    
                    cv2.putText(processed_frame, f"Blinks: {STATE['blink_count']}", (w - 120, h - 32), 
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
                    
                    relay_txt = "IGNITION CUT" if new_relay else "IGNITION ACTIVE"
                    relay_color = (0, 0, 255) if new_relay else (0, 255, 0)
                    cv2.putText(processed_frame, relay_txt, (w - 160, h - 12), 
                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, relay_color, 1)

                    # Draw animated eyes closed timer bar if eyes are closed
                    if current_closed and eyes_closed_duration > 0:
                        progress = min(eyes_closed_duration / CONFIG["danger_time_limit"], 1.0)
                        bar_w = int(w * progress)
                        cv2.rectangle(processed_frame, (0, 35), (bar_w, 42), hud_color, -1)

                    # Encode to jpg
                    _, jpeg_img = cv2.imencode('.jpg', processed_frame)
                    latest_processed_frame = jpeg_img.tobytes()

        except Exception as e:
            print(f"[PROCESS ERROR] Stream disconnected or failed: {e}")
            with lock:
                STATE["is_connected"] = False
            time.sleep(2.0) # Wait before reconnecting

    print("[PROCESS] Stream processing thread terminated.")

# ==========================================
# FASTAPI HTTP ENDPOINTS
# ==========================================
@app.get("/status")
def get_status():
    """Returns the current state and configuration details."""
    with lock:
        return {
            "state": STATE,
            "config": CONFIG
        }

@app.post("/reset")
def post_reset():
    """Manually resets alarm levels and turns ignition relay back ON."""
    global STATE
    with lock:
        STATE["alert_level"] = "GREEN"
        STATE["buzzer_active"] = False
        STATE["relay_active"] = False
        STATE["eyes_closed_duration"] = 0.0
    
    # Actuate hardware immediately
    update_esp32_hardware(True, False, False, False, False)
    return {"status": "success", "message": "System alerts and ignition reset."}

@app.post("/config")
def update_config(data: dict):
    """Updates config parameters on the fly."""
    global CONFIG
    with lock:
        for key, val in data.items():
            if key in CONFIG:
                # Type conversions
                if key in ["ear_threshold", "warning_time_limit", "danger_time_limit", "sustained_awake_time"]:
                    CONFIG[key] = float(val)
                elif key in ["closed_frames_threshold"]:
                    CONFIG[key] = int(val)
                elif key in ["latch_alarm"]:
                    CONFIG[key] = bool(val)
                else:
                    CONFIG[key] = str(val)
                    
    print(f"[CONFIG] Updated: {CONFIG}")
    return {"status": "success", "config": CONFIG}

@app.post("/override")
def post_override(data: dict):
    """Manually triggers hardware overrides for installation diagnostics."""
    global STATE
    with lock:
        STATE["manual_override"] = data.get("override", False)
        if STATE["manual_override"]:
            green = data.get("green", False)
            orange = data.get("orange", False)
            red = data.get("red", False)
            buzzer = data.get("buzzer", False)
            relay = data.get("relay", False)
            
            STATE["alert_level"] = "RED" if red else ("ORANGE" if orange else "GREEN")
            STATE["buzzer_active"] = buzzer
            STATE["relay_active"] = relay
            
            # Send hardware commands
            update_esp32_hardware(green, orange, red, buzzer, relay)
            
    return {"status": "success", "override_state": STATE}

# ==========================================
# STREAM FEED OVER FASTAPI
# ==========================================
def frame_generator():
    global latest_processed_frame
    while True:
        if latest_processed_frame is not None:
            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + latest_processed_frame + b'\r\n')
        time.sleep(0.04) # Cap stream delivery at 25 FPS to save network bandwidth

@app.get("/video_feed")
def get_video_feed():
    """Serves the real-time processed MJPEG stream to the web dashboard."""
    return StreamingResponse(frame_generator(), media_type="multipart/x-mixed-replace; boundary=frame")

# ==========================================
# WEBSOCKET REAL-TIME TELEMETRY
# ==========================================
async def telemetry_broadcaster():
    """Periodically broadcasts status updates to all open web dashboard connections."""
    while True:
        if active_websockets:
            with lock:
                payload = json.dumps({
                    "ear": STATE["current_ear"],
                    "alert_level": STATE["alert_level"],
                    "blink_count": STATE["blink_count"],
                    "eyes_closed_duration": STATE["eyes_closed_duration"],
                    "is_connected": STATE["is_connected"],
                    "buzzer_active": STATE["buzzer_active"],
                    "relay_active": STATE["relay_active"],
                    "fps": STATE["fps"],
                    "manual_override": STATE["manual_override"]
                })
            
            # Broadcast to all connected dashboard websockets
            for ws in list(active_websockets):
                try:
                    await ws.send_text(payload)
                except Exception:
                    active_websockets.remove(ws)
                    
        await asyncio.sleep(0.1) # Broadcast at 10Hz

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    active_websockets.append(websocket)
    print(f"[WS] Web client dashboard connected. Active clients: {len(active_websockets)}")
    try:
        while True:
            # Keep connection open and read incoming configuration updates if sent
            data = await websocket.receive_text()
            msg = json.loads(data)
            if msg.get("action") == "ping":
                await websocket.send_text(json.dumps({"action": "pong"}))
    except WebSocketDisconnect:
        active_websockets.remove(websocket)
        print(f"[WS] Client disconnected. Active clients: {len(active_websockets)}")

# ==========================================
# STARTUP / SHUTDOWN LIFECYCLE
# ==========================================
@app.on_event("startup")
def startup_event():
    # Start the core processing worker thread
    processing_thread = threading.Thread(target=stream_and_process, name="DrowsinessProcessor")
    processing_thread.daemon = True
    processing_thread.start()
    
    # Run the telemetry broadcaster in the event loop
    asyncio.create_task(telemetry_broadcaster())

@app.on_event("shutdown")
def shutdown_event():
    exit_event.set()
    print("[SERVER] Shutting down...")

if __name__ == "__main__":
    # Standard local address (using 8001 to avoid conflict with port 8000)
    uvicorn.run("server:app", host="0.0.0.0", port=8001, reload=False)
