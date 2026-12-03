// GuardianEye Dashboard JS Engine

const API_BASE = "http://localhost:8001";
const WS_BASE = "ws://localhost:8001/ws";

// Core WebSocket variable
let socket = null;
let reconnectInterval = 3000;
let isStreaming = false;

// DOM Cache
const connDot = document.getElementById("conn-dot");
const connText = document.getElementById("conn-text");
const espDot = document.getElementById("esp-dot");
const espText = document.getElementById("esp-text");
const apiStatusText = document.getElementById("api-status-text");

const videoFeed = document.getElementById("video-feed");
const videoPlaceholder = document.getElementById("video-placeholder");
const toggleStreamBtn = document.getElementById("toggle-stream-btn");
const toggleOverrideBtn = document.getElementById("toggle-override-btn");
const fpsBadge = document.getElementById("fps-badge");

const currentTimeHUD = document.getElementById("current-time");
const hudEAR = document.getElementById("hud-ear");
const hudBlink = document.getElementById("hud-blink");

const alertCard = document.getElementById("alert-status-card");
const alertLevelVal = document.getElementById("alert-level-val");
const alertDesc = document.getElementById("alert-desc");
const alertIcon = document.getElementById("alert-icon");
const closedTimeVal = document.getElementById("closed-time-val");
const closedProgressBar = document.getElementById("closed-progress");

const powerRing = document.getElementById("power-ring");
const ignitionStateText = document.getElementById("ignition-state-text");
const resetBtn = document.getElementById("reset-system-btn");

const threshValDisplay = document.getElementById("thresh-val-display");

// Configuration inputs
const configForm = document.getElementById("config-form");
const espIpInput = document.getElementById("esp32-ip-input");
const earThreshInput = document.getElementById("ear-thresh-input");
const warnTimeInput = document.getElementById("warn-time-input");
const dangerTimeInput = document.getElementById("danger-time-input");
const latchAlertInput = document.getElementById("latch-alert-input");
const saveConfigBtn = document.getElementById("save-config-btn");

// Modal Controls
const overrideModal = document.getElementById("override-modal");
const closeModalBtn = document.getElementById("close-modal-btn");
const deactivateOverrideBtn = document.getElementById("deactivate-override-btn");
const applyOverrideBtn = document.getElementById("apply-override-btn");

const checkGreen = document.getElementById("override-green");
const checkOrange = document.getElementById("override-orange");
const checkRed = document.getElementById("override-red");
const checkBuzzer = document.getElementById("override-buzzer");
const checkRelay = document.getElementById("override-relay");

// Chart.js Configuration
let earChart = null;
const maxChartPoints = 40;
let chartLabels = Array(maxChartPoints).fill("");
let chartData = Array(maxChartPoints).fill(0.3);

// ==========================================
// INITIALIZATION
// ==========================================
document.addEventListener("DOMContentLoaded", () => {
    initChart();
    connectWebSocket();
    fetchCurrentConfigAndState();
    setupEventHandlers();
    
    // Start HUD clock tick
    setInterval(updateHUDClock, 1000);
});

// ==========================================
// REAL-TIME GRAPH (CHART.JS)
// ==========================================
function initChart() {
    const ctx = document.getElementById("earChart").getContext("2d");
    
    // Custom gradient for under chart line
    const gradient = ctx.createLinearGradient(0, 0, 0, 180);
    gradient.addColorStop(0, 'rgba(59, 130, 246, 0.25)');
    gradient.addColorStop(1, 'rgba(59, 130, 246, 0.00)');

    earChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: chartLabels,
            datasets: [{
                label: 'Eye Aspect Ratio (EAR)',
                data: chartData,
                borderColor: '#3b82f6',
                borderWidth: 2,
                pointRadius: 0,
                fill: true,
                backgroundColor: gradient,
                tension: 0.3
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false }
            },
            scales: {
                x: { display: false },
                y: {
                    min: 0.0,
                    max: 0.45,
                    grid: {
                        color: 'rgba(255, 255, 255, 0.05)'
                    },
                    ticks: {
                        color: '#8c8da6',
                        font: { family: 'Orbitron', size: 9 }
                    }
                }
            }
        }
    });
}

function updateChart(newEAR) {
    if (!earChart) return;
    
    chartData.push(newEAR);
    chartData.shift();
    
    earChart.update('none'); // Update without animation for rendering performance
}

// ==========================================
// WEBSOCKET COMMUNICATION
// ==========================================
function connectWebSocket() {
    console.log(`[WS] Connecting to: ${WS_BASE}`);
    socket = new WebSocket(WS_BASE);

    socket.onopen = () => {
        console.log("[WS] Connected to backend.");
        updateConnectionUI(true);
    };

    socket.onmessage = (event) => {
        try {
            const data = JSON.parse(event.data);
            handleTelemetry(data);
        } catch (e) {
            console.error("[WS] Error parsing telemetry message:", e);
        }
    };

    socket.onclose = () => {
        console.log("[WS] Disconnected. Reconnecting...");
        updateConnectionUI(false);
        setTimeout(connectWebSocket, reconnectInterval);
    };

    socket.onerror = (err) => {
        console.error("[WS] Socket error:", err);
        socket.close();
    };
}

function updateConnectionUI(connected) {
    if (connected) {
        connDot.className = "dot connected";
        connText.textContent = "CONNECTED TO BACKEND";
        apiStatusText.textContent = "ONLINE (WS Active)";
        apiStatusText.style.color = "var(--color-green)";
        
        // Enable buttons
        toggleStreamBtn.removeAttribute("disabled");
        toggleOverrideBtn.removeAttribute("disabled");
        resetBtn.removeAttribute("disabled");
        saveConfigBtn.removeAttribute("disabled");
    } else {
        connDot.className = "dot disconnected";
        connText.textContent = "DISCONNECTED FROM BACKEND";
        apiStatusText.textContent = "OFFLINE";
        apiStatusText.style.color = "var(--color-red)";
        
        espDot.className = "dot disconnected";
        espText.textContent = "ESP32-CAM: OFFLINE";
        
        // Disable controls
        toggleStreamBtn.setAttribute("disabled", "true");
        toggleOverrideBtn.setAttribute("disabled", "true");
        resetBtn.setAttribute("disabled", "true");
        saveConfigBtn.setAttribute("disabled", "true");
        
        stopStream();
    }
}

// ==========================================
// TELEMETRY PROCESSING AND STATE RENDERING
// ==========================================
function handleTelemetry(data) {
    // 1. ESP32 Connection Status
    if (data.is_connected) {
        espDot.className = "dot connected";
        espText.textContent = "ESP32-CAM: ONLINE";
    } else {
        espDot.className = "dot disconnected";
        espText.textContent = "ESP32-CAM: OFFLINE";
    }

    // 2. HUD text updates
    fpsBadge.textContent = `${data.fps} FPS`;
    hudEAR.textContent = `EAR: ${data.ear.toFixed(2)}`;
    hudBlink.textContent = `BLINKS: ${data.blink_count}`;

    // 3. Eye closed timer progress
    closedTimeVal.textContent = `${data.eyes_closed_duration.toFixed(1)}s`;
    
    // Fetch limit directly from configs to calculate ratio
    const limit = parseFloat(dangerTimeInput.value) || 2.5;
    const progressPercent = Math.min((data.eyes_closed_duration / limit) * 100, 100);
    closedProgressBar.style.width = `${progressPercent}%`;

    // 4. Alert card styling mapping
    alertLevelVal.textContent = data.alert_level;
    
    // Clear old classes
    alertCard.className = "card alert-card";
    
    if (data.alert_level === "GREEN") {
        alertCard.classList.add("state-green");
        alertDesc.textContent = "Eyes open. Driving conditions optimal.";
        alertIcon.className = "fa-solid fa-shield-halved";
    } else if (data.alert_level === "ORANGE") {
        alertCard.classList.add("state-orange");
        alertDesc.textContent = "Warning! Heavy eyes/distraction detected.";
        alertIcon.className = "fa-solid fa-triangle-exclamation";
    } else if (data.alert_level === "RED") {
        alertCard.classList.add("state-red");
        alertDesc.textContent = "DANGER! Driver sleeping. Ignition Cut triggered!";
        alertIcon.className = "fa-solid fa-skull-crossbones";
    }

    // 5. Ignition panel status rendering
    if (data.relay_active) {
        powerRing.className = "power-ring inactive"; // Energized relay cut
        ignitionStateText.textContent = "IGNITION CUT-OFF!";
        ignitionStateText.style.color = "var(--color-red)";
        resetBtn.classList.remove("btn-secondary");
        resetBtn.classList.add("btn-danger");
    } else {
        powerRing.className = "power-ring active";
        ignitionStateText.textContent = "IGNITION ACTIVE";
        ignitionStateText.style.color = "var(--color-green)";
        resetBtn.classList.remove("btn-danger");
        resetBtn.classList.add("btn-secondary");
    }

    // 6. Update line graph
    updateChart(data.ear);
}

// ==========================================
// HTTP ENDPOINTS AND USER INPUT INTERACTION
// ==========================================
async function fetchCurrentConfigAndState() {
    try {
        const response = await fetch(`${API_BASE}/status`);
        if (!response.ok) return;
        const data = await response.json();
        
        // Populated parameters in input fields
        espIpInput.value = data.config.esp32_ip;
        earThreshInput.value = data.config.ear_threshold;
        warnTimeInput.value = data.config.warning_time_limit;
        dangerTimeInput.value = data.config.danger_time_limit;
        latchAlertInput.checked = data.config.latch_alarm;
        
        threshValDisplay.textContent = `Thresh: ${data.config.ear_threshold}`;
    } catch (e) {
        console.error("Failed to load initial configuration:", e);
    }
}

function setupEventHandlers() {
    // Stream Toggle
    toggleStreamBtn.addEventListener("click", () => {
        if (isStreaming) {
            stopStream();
        } else {
            startStream();
        }
    });

    // Save Configurations
    configForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        
        const payload = {
            esp32_ip: espIpInput.value.trim(),
            ear_threshold: parseFloat(earThreshInput.value),
            warning_time_limit: parseFloat(warnTimeInput.value),
            danger_time_limit: parseFloat(dangerTimeInput.value),
            latch_alarm: latchAlertInput.checked
        };
        
        try {
            const res = await fetch(`${API_BASE}/config`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (data.status === "success") {
                threshValDisplay.textContent = `Thresh: ${payload.ear_threshold}`;
                alert("Configuration parameters applied successfully.");
            }
        } catch (err) {
            alert(`Failed to save configuration: ${err}`);
        }
    });

    // Reset System Alerts
    resetBtn.addEventListener("click", async () => {
        try {
            const res = await fetch(`${API_BASE}/reset`, { method: "POST" });
            const data = await res.json();
            if (data.status === "success") {
                console.log("System manually reset.");
            }
        } catch (err) {
            console.error("Failed to trigger reset:", err);
        }
    });

    // Open Diagnostics Override Modal
    toggleOverrideBtn.addEventListener("click", () => {
        overrideModal.classList.add("show");
    });

    closeModalBtn.addEventListener("click", () => {
        overrideModal.classList.remove("show");
    });

    // Submit Override states
    applyOverrideBtn.addEventListener("click", async () => {
        const payload = {
            override: true,
            green: checkGreen.checked,
            orange: checkOrange.checked,
            red: checkRed.checked,
            buzzer: checkBuzzer.checked,
            relay: checkRelay.checked
        };
        
        try {
            await fetch(`${API_BASE}/override`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
        } catch (err) {
            console.error("Failed to send override states:", err);
        }
    });

    // Deactivate Override
    deactivateOverrideBtn.addEventListener("click", async () => {
        try {
            await fetch(`${API_BASE}/override`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ override: false })
            });
            // Clear checks
            checkGreen.checked = false;
            checkOrange.checked = false;
            checkRed.checked = false;
            checkBuzzer.checked = false;
            checkRelay.checked = false;
            
            overrideModal.classList.remove("show");
        } catch (err) {
            console.error("Failed to stop override mode:", err);
        }
    });
}

function startStream() {
    isStreaming = true;
    videoFeed.src = `${API_BASE}/video_feed`;
    videoFeed.style.display = "block";
    videoPlaceholder.style.display = "none";
    toggleStreamBtn.innerHTML = `<i class="fa-solid fa-stop"></i> STOP STREAM`;
    toggleStreamBtn.classList.remove("btn-primary");
    toggleStreamBtn.classList.add("btn-secondary");
}

function stopStream() {
    isStreaming = false;
    videoFeed.src = "";
    videoFeed.style.display = "none";
    videoPlaceholder.style.display = "flex";
    toggleStreamBtn.innerHTML = `<i class="fa-solid fa-play"></i> START STREAM`;
    toggleStreamBtn.classList.remove("btn-secondary");
    toggleStreamBtn.classList.add("btn-primary");
    fpsBadge.textContent = "0.0 FPS";
}

// ==========================================
// UTILITIES
// ==========================================
function updateHUDClock() {
    const now = new Date();
    const timeStr = now.toTimeString().split(' ')[0];
    currentTimeHUD.textContent = timeStr;
}
