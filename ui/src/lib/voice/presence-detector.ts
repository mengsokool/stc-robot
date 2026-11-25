/**
 * Lightweight In-Browser Presence & Dwell Detector
 * 
 * Uses HTML5 Camera Stream + High-Efficiency Frame Difference / Motion Density
 * and native window.FaceDetector (when available in Chromium/Android/PWA)
 * to detect when a visitor approaches and pauses in front of the kiosk.
 */

export interface PresenceDetectorOptions {
  dwellTimeMs?: number; // Time user must stay in front of camera to trigger (default: 1500ms)
  cooldownMs?: number; // Minimum time between auto-triggers (default: 40000ms)
  onUserApproached?: () => void;
  onUserDeparted?: () => void;
  onStatusChange?: (status: "idle" | "detecting" | "present" | "cooldown") => void;
}

export class PresenceDetector {
  private video: HTMLVideoElement | null = null;
  private canvas: HTMLCanvasElement | null = null;
  private ctx: CanvasRenderingContext2D | null = null;
  private stream: MediaStream | null = null;
  private animFrameId: number | null = null;

  private isRunning = false;
  private dwellTimeMs: number;
  private cooldownMs: number;
  private onUserApproached?: () => void;
  private onUserDeparted?: () => void;
  private onStatusChange?: (status: "idle" | "detecting" | "present" | "cooldown") => void;

  private presenceStartTime: number | null = null;
  private lastDetectedTime: number = 0;
  private lastTriggerTime: number = 0;
  private isUserPresent = false;
  private prevFrameData: Uint8ClampedArray | null = null;
  private backgroundFrameData: Uint8ClampedArray | null = null;
  private backgroundUpdateTimer = 0;
  private hasNativeFaceDetector = false;
  private nativeFaceDetector: any = null;

  constructor(options: PresenceDetectorOptions = {}) {
    this.dwellTimeMs = options.dwellTimeMs ?? 1400;
    this.cooldownMs = options.cooldownMs ?? 30000;
    this.onUserApproached = options.onUserApproached;
    this.onUserDeparted = options.onUserDeparted;
    this.onStatusChange = options.onStatusChange;

    if (typeof window !== "undefined" && "FaceDetector" in window) {
      try {
        this.nativeFaceDetector = new (window as any).FaceDetector({
          fastMode: true,
          maxDetectedFaces: 3,
        });
        this.hasNativeFaceDetector = true;
      } catch {
        this.hasNativeFaceDetector = false;
      }
    }
  }

  async start(): Promise<boolean> {
    if (this.isRunning) return true;
    if (typeof window === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      console.warn("[PresenceDetector] MediaDevices API not available");
      return false;
    }

    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        video: {
          width: { ideal: 320 },
          height: { ideal: 240 },
          facingMode: "user",
          frameRate: { ideal: 10 },
        },
        audio: false,
      });

      this.video = document.createElement("video");
      this.video.srcObject = this.stream;
      this.video.playsInline = true;
      this.video.muted = true;
      await this.video.play();

      this.canvas = document.createElement("canvas");
      this.canvas.width = 64;
      this.canvas.height = 48;
      this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });

      this.isRunning = true;
      this.prevFrameData = null;
      this.backgroundFrameData = null;
      this.backgroundUpdateTimer = 0;
      this.presenceStartTime = null;
      this.lastDetectedTime = 0;
      this.isUserPresent = false;
      this.onStatusChange?.("idle");
      this.loop();
      return true;
    } catch (err) {
      console.warn("[PresenceDetector] Camera access denied or not available:", err);
      return false;
    }
  }

  stop() {
    this.isRunning = false;
    if (this.animFrameId) {
      cancelAnimationFrame(this.animFrameId);
      this.animFrameId = null;
    }
    if (this.stream) {
      try {
        this.stream.getTracks().forEach((t) => {
          t.stop();
          t.enabled = false;
        });
      } catch (e) {
        console.warn("[PresenceDetector] Error stopping tracks:", e);
      }
      this.stream = null;
    }
    if (this.video) {
      try {
        this.video.pause();
        this.video.srcObject = null;
      } catch {}
      this.video = null;
    }
    this.canvas = null;
    this.ctx = null;
    this.prevFrameData = null;
    this.backgroundFrameData = null;
    this.presenceStartTime = null;
    this.isUserPresent = false;
    this.onStatusChange?.("idle");
  }

  triggerCooldown() {
    this.lastTriggerTime = Date.now();
    this.presenceStartTime = null;
    this.lastDetectedTime = 0;
    this.onStatusChange?.("cooldown");
  }

  private async detectFrame(): Promise<boolean> {
    if (!this.video || !this.ctx || !this.canvas) return false;
    if (this.video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return false;

    // 1. Try Native Hardware FaceDetector API if supported (Chromium/Android)
    if (this.hasNativeFaceDetector && this.nativeFaceDetector) {
      try {
        const faces = await this.nativeFaceDetector.detect(this.video);
        if (faces && faces.length > 0) {
          return true;
        }
      } catch {
        // Fallback to motion/silhouette density
      }
    }

    // 2. High-Efficiency Spatial Luminance & Motion Density Filter
    this.ctx.drawImage(this.video, 0, 0, 64, 48);
    const imgData = this.ctx.getImageData(0, 0, 64, 48);
    const data = imgData.data;

    let centerPixels = 0;
    let diffPixels = 0;
    let bgDiffPixels = 0;

    // Scan center 60% of viewport (where a person standing in front would be)
    const minX = 12;
    const maxX = 52;
    const minY = 6;
    const maxY = 42;

    // Seed background model if not set yet
    if (!this.backgroundFrameData) {
      this.backgroundFrameData = new Uint8ClampedArray(data);
    }

    for (let y = minY; y < maxY; y++) {
      for (let x = minX; x < maxX; x++) {
        const idx = (y * 64 + x) * 4;
        const lum = 0.299 * data[idx] + 0.587 * data[idx + 1] + 0.114 * data[idx + 2];
        centerPixels++;

        // Frame-to-frame micro-motion
        if (this.prevFrameData) {
          const prevLum =
            0.299 * this.prevFrameData[idx] +
            0.587 * this.prevFrameData[idx + 1] +
            0.114 * this.prevFrameData[idx + 2];
          if (Math.abs(lum - prevLum) > 14) {
            diffPixels++;
          }
        }

        // Long-term background difference (silhouette occupancy)
        if (this.backgroundFrameData) {
          const bgLum =
            0.299 * this.backgroundFrameData[idx] +
            0.587 * this.backgroundFrameData[idx + 1] +
            0.114 * this.backgroundFrameData[idx + 2];
          if (Math.abs(lum - bgLum) > 22) {
            bgDiffPixels++;
          }
        }
      }
    }

    this.prevFrameData = new Uint8ClampedArray(data);

    // Slowly adapt background only when no visitor is present
    this.backgroundUpdateTimer++;
    if (!this.isUserPresent && this.backgroundUpdateTimer % 30 === 0) {
      this.backgroundFrameData = new Uint8ClampedArray(data);
    }

    const motionFraction = diffPixels / centerPixels;
    const bgDifferenceFraction = bgDiffPixels / centerPixels;

    // Presence Criteria:
    // A. Dynamic motion approaching: noticeable movement in central zone
    const hasMotion = motionFraction > 0.035 && motionFraction < 0.75;
    // B. Stationary human occupancy: person stands still, silhouette covers central zone
    const hasOccupancy = bgDifferenceFraction > 0.18;

    return hasMotion || (this.isUserPresent && hasOccupancy);
  }

  private loop = async () => {
    if (!this.isRunning) return;

    const now = Date.now();
    const inCooldown = now - this.lastTriggerTime < this.cooldownMs;

    if (inCooldown) {
      this.onStatusChange?.("cooldown");
    } else {
      const isDetected = await this.detectFrame();

      if (isDetected) {
        this.lastDetectedTime = now;
        if (!this.presenceStartTime) {
          this.presenceStartTime = now;
          this.onStatusChange?.("detecting");
        } else {
          const elapsed = now - this.presenceStartTime;
          if (elapsed >= this.dwellTimeMs && !this.isUserPresent) {
            this.isUserPresent = true;
            this.onStatusChange?.("present");
            this.onUserApproached?.();
          }
        }
      } else {
        // Hysteresis: Hold presence for at least 3500ms after last detection
        // This prevents brief motionless moments or small camera drops from flicking state
        const timeSinceLastDetection = now - this.lastDetectedTime;
        const DEPARTURE_THRESHOLD_MS = 3500;

        if (timeSinceLastDetection > DEPARTURE_THRESHOLD_MS) {
          if (this.presenceStartTime) {
            this.presenceStartTime = null;
            if (this.isUserPresent) {
              this.isUserPresent = false;
              this.onUserDeparted?.();
            }
            this.onStatusChange?.("idle");
          }
        }
      }
    }

    // Run at ~8-10 fps (every 110ms) to preserve CPU/battery
    setTimeout(() => {
      if (this.isRunning) {
        this.animFrameId = requestAnimationFrame(this.loop);
      }
    }, 110);
  };
}
