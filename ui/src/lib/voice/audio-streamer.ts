/**
 * Ultra-low latency Pure Web Audio streamer for Gemini Live API
 * - Mic capture + linear interpolation resampler to 16kHz PCM (Mono, Little Endian)
 * - Raw AudioBuffer stream player (24kHz)
 */

export interface AudioRecorderOptions {
  onAudioData: (base64PCM: string) => void;
  onVolumeChange?: (vol: number) => void;
  onSpeechStart?: () => void;
  onSpeechEnd?: () => void;
  onDuckingStats?: (stats: { rms: number; gain: number; isSpeech: boolean }) => void;
  /**
   * How the mic behaves while the agent is speaking (see setAgentSpeaking):
   * - "normal": same rules as when the agent is silent (any detected speech is sent and can interrupt)
   * - "strict": only loud, sustained speech gets through, so a visitor right at the device can
   *   interrupt but voices further away cannot
   * - "off": the mic is not sent at all while the agent speaks (default)
   */
  bargeIn?: BargeInMode;
  /** Minimum RMS (0..1) to count as barge-in speech in "strict" mode. */
  bargeInMinRms?: number;
}

export type BargeInMode = "normal" | "strict" | "off";

// Speech frames are ~21ms (1024 samples at 48kHz).
const NORMAL_ONSET_FRAMES = 3; // ~65ms
const BARGE_IN_ONSET_FRAMES = 12; // ~250ms of sustained loud speech
export const DEFAULT_BARGE_IN_MIN_RMS = 0.06;

export class AudioRecorder {
  private audioContext: AudioContext | null = null;
  private mediaStream: MediaStream | null = null;
  private processor: ScriptProcessorNode | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private onAudioData: (base64PCM: string) => void;
  private onVolumeChange?: (vol: number) => void;
  private onSpeechStart?: () => void;
  private onSpeechEnd?: () => void;
  private onDuckingStats?: (stats: { rms: number; gain: number; isSpeech: boolean }) => void;
  private lastFrameAt = 0;
  private currentGain = 1.0;
  private lastSpeechTime = 0;
  private trailingSilenceFrames = 10;
  private preRollBuffer: string[] = [];
  private isStreamingTurn = false;
  private isSpeechActiveState = false;
  private ambientNoiseFloor = 0.015;
  private consecutiveSpeechFrames = 0;
  private readonly MAX_PREROLL_CHUNKS = 8; // ~170ms pre-roll lookahead buffer
  private isMuted = false;
  private bargeIn: BargeInMode = "off";
  private bargeInMinRms = DEFAULT_BARGE_IN_MIN_RMS;
  private isAgentSpeaking = false;

  /** Call when agent playback starts/stops so barge-in rules apply only while it talks. */
  setAgentSpeaking(speaking: boolean) {
    if (speaking === this.isAgentSpeaking) return;
    this.isAgentSpeaking = speaking;
    // Start counting from zero under the new rules.
    this.consecutiveSpeechFrames = 0;
  }

  setMuted(muted: boolean) {
    this.isMuted = muted;
    if (muted) {
      this.onVolumeChange?.(0);
      this.preRollBuffer = [];
      this.isStreamingTurn = false;
      this.isSpeechActiveState = false;
    }
  }

  getMuted() {
    return this.isMuted;
  }

  constructor(options: AudioRecorderOptions | ((base64PCM: string) => void), onVolumeChange?: (vol: number) => void) {
    if (typeof options === "function") {
      this.onAudioData = options;
      this.onVolumeChange = onVolumeChange;
    } else {
      this.onAudioData = options.onAudioData;
      this.onVolumeChange = options.onVolumeChange;
      this.onSpeechStart = options.onSpeechStart;
      this.onSpeechEnd = options.onSpeechEnd;
      this.onDuckingStats = options.onDuckingStats;
      this.bargeIn = options.bargeIn ?? "off";
      this.bargeInMinRms = options.bargeInMinRms ?? DEFAULT_BARGE_IN_MIN_RMS;
    }
  }

  async start() {
    // Advanced DSP Constraints: enforce hardware noise suppression & echo cancellation
    this.mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        // Chromium & Safari Advanced Speech Enhancement flags:
        ...({
          googEchoCancellation: true,
          googAutoGainControl: true,
          googNoiseSuppression: true,
          googHighpassFilter: true,
          googTypingNoiseDetection: true,
        } as Record<string, boolean>)
      },
    });

    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    this.audioContext = new AudioCtx();
    if (this.audioContext.state === "suspended") {
      await this.audioContext.resume();
    }

    const inputSampleRate = this.audioContext.sampleRate;
    const targetSampleRate = 16000;

    this.source = this.audioContext.createMediaStreamSource(this.mediaStream);

    // Highpass Vocal Filter: Cut sub-140Hz rumble, vehicle engine noise, road vibrations & fan hum
    const vocalFilter = this.audioContext.createBiquadFilter();
    vocalFilter.type = "highpass";
    vocalFilter.frequency.value = 140;

    // Fast Hardware FFT Analyser for Vocal Formant Detection
    const analyser = this.audioContext.createAnalyser();
    analyser.fftSize = 256;
    analyser.smoothingTimeConstant = 0.25;
    this.analyser = analyser;
    const freqData = new Uint8Array(analyser.frequencyBinCount);

    // Buffer size 1024 -> ~21ms at 48kHz (Ultra-fast response)
    this.processor = this.audioContext.createScriptProcessor(1024, 1, 1);

    this.source.connect(vocalFilter);
    vocalFilter.connect(analyser);
    vocalFilter.connect(this.processor);
    this.processor.connect(this.audioContext.destination);

    this.lastFrameAt = Date.now();
    this.processor.onaudioprocess = (e) => {
      this.lastFrameAt = Date.now();
      if (this.isMuted) {
        return;
      }
      if (this.isAgentSpeaking && this.bargeIn === "off") {
        // Half-duplex: drop the mic entirely while the agent talks. Reset quietly: firing
        // onSpeechEnd here would signal a user turn and cut the agent's reply.
        this.isSpeechActiveState = false;
        this.isStreamingTurn = false;
        this.preRollBuffer = [];
        this.currentGain = 0;
        this.trailingSilenceFrames = 0;
        this.consecutiveSpeechFrames = 0;
        this.onVolumeChange?.(0);
        return;
      }
      const inputBuffer = e.inputBuffer.getChannelData(0);

      // RMS volume calculation
      let sum = 0;
      for (let i = 0; i < inputBuffer.length; i++) {
        sum += inputBuffer[i] * inputBuffer[i];
      }
      const rms = Math.sqrt(sum / inputBuffer.length);

      // Dynamic ambient noise floor estimation (slow continuous tracker)
      if (rms < this.ambientNoiseFloor * 1.5 || this.ambientNoiseFloor === 0) {
        this.ambientNoiseFloor = this.ambientNoiseFloor === 0 
          ? rms 
          : this.ambientNoiseFloor * 0.95 + rms * 0.05;
      }

      // --- True Voice Activity Detection (VAD) ---
      // Distinguishes Human Voice from Traffic, Passing Cars, Wind & Ambient Noise
      analyser.getByteFrequencyData(freqData);

      // 1. Zero-Crossing Rate (ZCR)
      let zeroCrossings = 0;
      for (let i = 1; i < inputBuffer.length; i++) {
        if ((inputBuffer[i] >= 0 && inputBuffer[i - 1] < 0) || (inputBuffer[i] < 0 && inputBuffer[i - 1] >= 0)) {
          zeroCrossings++;
        }
      }

      // 2. Formant vs Noise Band Spectral Ratio
      // Human voice fundamentals & formants: 300Hz - 3200Hz
      // Low traffic rumble (< 180Hz) is filtered; High ambient noise (> 3800Hz)
      const binWidth = inputSampleRate / analyser.fftSize;
      const minVocalBin = Math.max(1, Math.floor(300 / binWidth));
      const maxVocalBin = Math.min(analyser.frequencyBinCount - 1, Math.floor(3200 / binWidth));
      const minNoiseBin = Math.min(analyser.frequencyBinCount - 1, Math.floor(4000 / binWidth));
      const maxNoiseBin = Math.min(analyser.frequencyBinCount - 1, Math.floor(12000 / binWidth));

      let vocalSum = 0;
      for (let i = minVocalBin; i <= maxVocalBin; i++) vocalSum += freqData[i];
      const avgVocal = vocalSum / (maxVocalBin - minVocalBin + 1);

      let noiseSum = 0;
      for (let i = minNoiseBin; i <= maxNoiseBin; i++) noiseSum += freqData[i];
      const avgNoise = noiseSum / (maxNoiseBin - minNoiseBin + 1);

      // Human voice criteria:
      // A. Volume must be noticeably above current ambient noise floor
      const minRmsThreshold = Math.max(0.028, this.ambientNoiseFloor * 2.2);
      const isAboveNoiseFloor = rms >= minRmsThreshold;

      // B. Harmonic structure: normal speech crossings (40 to 190)
      const isVoiceHarmonic = zeroCrossings >= 30 && zeroCrossings <= 200;

      // C. Vocal formant band must clearly dominate over high-frequency background noise
      const isVocalDominant = avgVocal > 32 && (avgVocal > avgNoise * 1.35);

      // D. While the agent is talking ("strict"), only a voice that is loud relative to both an
      //    absolute floor and the room counts: someone at the device, not people nearby.
      const isBargeInGated = this.isAgentSpeaking && this.bargeIn === "strict";
      const isLoudEnoughToBargeIn =
        !isBargeInGated || rms >= Math.max(this.bargeInMinRms, this.ambientNoiseFloor * 3.5);

      const isCurrentChunkSpeech =
        isAboveNoiseFloor && isVoiceHarmonic && isVocalDominant && isLoudEnoughToBargeIn;
      const now = Date.now();

      // Multi-frame onset confirmation to reject transient vehicle spikes:
      // Must sustain speech characteristics for at least 3 consecutive frames (~65ms) before triggering
      if (isCurrentChunkSpeech) {
        this.consecutiveSpeechFrames++;
      } else {
        this.consecutiveSpeechFrames = Math.max(0, this.consecutiveSpeechFrames - 1);
      }

      const onsetFrames = isBargeInGated ? BARGE_IN_ONSET_FRAMES : NORMAL_ONSET_FRAMES;
      const isConfirmedSpeech = this.consecutiveSpeechFrames >= onsetFrames;

      if (isConfirmedSpeech) {
        this.lastSpeechTime = now;
      }

      // Hangover / Hold Time: 520ms (Prevents cutting off between natural word pauses)
      const HOLD_TIME_MS = 520;
      const isHolding = now - this.lastSpeechTime < HOLD_TIME_MS;
      const isVoiceActive = isConfirmedSpeech || isHolding;

      // Speech Turn State Machine Triggers
      if (isVoiceActive && !this.isSpeechActiveState) {
        this.isSpeechActiveState = true;
        this.onSpeechStart?.();
      } else if (!isVoiceActive && this.isSpeechActiveState) {
        this.isSpeechActiveState = false;
        this.onSpeechEnd?.();
      }

      const targetGain = isVoiceActive ? 1.0 : 0.0;
      const smoothing = targetGain > this.currentGain ? 0.45 : 0.2;
      this.currentGain += (targetGain - this.currentGain) * smoothing;
      if (!isVoiceActive && this.currentGain < 0.005) {
        this.currentGain = 0;
      }

      const speechVolume = isVoiceActive ? Math.min(1, rms * 5.5 * this.currentGain) : 0;
      this.onVolumeChange?.(speechVolume);

      this.onDuckingStats?.({
        rms: Math.round(rms * 1000) / 10,
        gain: Math.round(this.currentGain * 100),
        isSpeech: isVoiceActive
      });

      // Fast Linear Resampling to 16kHz
      let pcm16Raw: Int16Array;
      if (inputSampleRate === targetSampleRate) {
        pcm16Raw = new Int16Array(inputBuffer.length);
        for (let i = 0; i < inputBuffer.length; i++) {
          const s = Math.max(-1, Math.min(1, inputBuffer[i]));
          pcm16Raw[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
        }
      } else {
        const ratio = inputSampleRate / targetSampleRate;
        const outLength = Math.round(inputBuffer.length / ratio);
        pcm16Raw = new Int16Array(outLength);
        for (let i = 0; i < outLength; i++) {
          const originalIndex = Math.min(Math.floor(i * ratio), inputBuffer.length - 1);
          const s = Math.max(-1, Math.min(1, inputBuffer[originalIndex]));
          pcm16Raw[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
        }
      }

      // Convert raw PCM to base64
      const rawBytes = new Uint8Array(pcm16Raw.buffer);
      let rawBinary = "";
      for (let i = 0; i < rawBytes.byteLength; i++) {
        rawBinary += String.fromCharCode(rawBytes[i]);
      }
      const rawBase64 = btoa(rawBinary);

      const shouldStreamAudio = isVoiceActive || this.currentGain > 0 || this.trailingSilenceFrames > 0;

      if (isVoiceActive || this.currentGain > 0) {
        this.trailingSilenceFrames = 8;
      } else if (this.trailingSilenceFrames > 0) {
        this.trailingSilenceFrames--;
      }

      if (shouldStreamAudio) {
        if (!this.isStreamingTurn) {
          this.isStreamingTurn = true;
          for (const preChunk of this.preRollBuffer) {
            this.onAudioData(preChunk);
          }
          this.preRollBuffer = [];
        }

        let pcm16Out: Int16Array;
        if (this.currentGain >= 0.99) {
          pcm16Out = pcm16Raw;
        } else {
          pcm16Out = new Int16Array(pcm16Raw.length);
          for (let i = 0; i < pcm16Raw.length; i++) {
            pcm16Out[i] = Math.round(pcm16Raw[i] * this.currentGain);
          }
        }

        const bytes = new Uint8Array(pcm16Out.buffer);
        let binary = "";
        for (let i = 0; i < bytes.byteLength; i++) {
          binary += String.fromCharCode(bytes[i]);
        }
        this.onAudioData(btoa(binary));
      } else {
        this.isStreamingTurn = false;
        this.preRollBuffer.push(rawBase64);
        if (this.preRollBuffer.length > this.MAX_PREROLL_CHUNKS) {
          this.preRollBuffer.shift();
        }
      }
    };
  }

  /** No sound is arriving any more (USB mic dropped out, audio context stopped by the system). */
  get isStalled() {
    return this.processor !== null && Date.now() - this.lastFrameAt > 3000;
  }

  /** Opens the microphone again after it stalled. */
  async restart() {
    this.stop();
    await this.start();
  }

  stop() {
    this.processor?.disconnect();
    this.analyser?.disconnect();
    this.source?.disconnect();
    this.mediaStream?.getTracks().forEach((t) => t.stop());
    void this.audioContext?.close();

    this.processor = null;
    this.analyser = null;
    this.source = null;
    this.mediaStream = null;
    this.audioContext = null;
    this.isStreamingTurn = false;
    this.isSpeechActiveState = false;
    this.onVolumeChange?.(0);
  }
}

export class AudioStreamPlayer {
  private audioContext: AudioContext | null = null;
  private masterGain: GainNode | null = null;
  private volume = 1.0;
  private scheduledTime = 0;
  private expectedEndAt = 0; // wall clock (ms) when everything queued should have played
  public isPlaying = false;
  private activeSources: Set<AudioBufferSourceNode> = new Set();
  private onVolumeChange?: (vol: number) => void;
  private onPlaybackChange?: (playing: boolean) => void;

  constructor(
    onVolumeChange?: (vol: number) => void,
    onPlaybackChange?: (playing: boolean) => void
  ) {
    this.onVolumeChange = onVolumeChange;
    this.onPlaybackChange = onPlaybackChange;
  }

  private initContext() {
    if (!this.audioContext || this.audioContext.state === "closed") {
      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.audioContext = new AudioCtx({ sampleRate: 24000 });
      this.masterGain = this.audioContext.createGain();
      this.masterGain.gain.setValueAtTime(this.volume, this.audioContext.currentTime);
      this.masterGain.connect(this.audioContext.destination);
    }
    if (this.audioContext.state === "suspended") {
      void this.audioContext.resume();
    }
    if (this.masterGain && this.audioContext) {
      this.masterGain.gain.setValueAtTime(this.volume, this.audioContext.currentTime);
    }
  }

  /** 0..1, the robot's volume setting from the staff menu. */
  setVolume(volume: number) {
    this.volume = Math.min(1, Math.max(0, volume));
    if (this.masterGain && this.audioContext) {
      this.masterGain.gain.setValueAtTime(this.volume, this.audioContext.currentTime);
    }
  }

  playChunk(base64PCM: string) {
    this.initContext();
    if (!this.audioContext || !this.masterGain) return;

    // Decode base64 to Float32
    const binary = atob(base64PCM);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    const int16 = new Int16Array(bytes.buffer);
    const float32 = new Float32Array(int16.length);
    let sum = 0;
    for (let i = 0; i < int16.length; i++) {
      const val = int16[i] / (int16[i] < 0 ? 0x8000 : 0x7fff);
      float32[i] = val;
      sum += val * val;
    }

    const rms = Math.sqrt(sum / int16.length);
    this.onVolumeChange?.(Math.min(1, rms * 4));

    const audioBuffer = this.audioContext.createBuffer(1, float32.length, 24000);
    audioBuffer.getChannelData(0).set(float32);

    const source = this.audioContext.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(this.masterGain);

    const now = this.audioContext.currentTime;
    // Jitter buffer lookahead: min 20ms to prevent underflow clicks
    if (this.scheduledTime < now) {
      this.scheduledTime = now + 0.02;
    }

    source.start(this.scheduledTime);
    this.activeSources.add(source);

    if (!this.isPlaying) {
      this.isPlaying = true;
      this.onPlaybackChange?.(true);
    }
    this.scheduledTime += audioBuffer.duration;
    this.expectedEndAt = Math.max(this.expectedEndAt, Date.now()) + audioBuffer.duration * 1000;

    source.onended = () => {
      this.activeSources.delete(source);
      if (this.audioContext && this.scheduledTime <= this.audioContext.currentTime + 0.04) {
        this.isPlaying = false;
        this.scheduledTime = 0;
        this.onPlaybackChange?.(false);
        this.onVolumeChange?.(0);
      }
    };
  }

  /**
   * Playback that should have ended but never reported it: the audio device or context
   * stopped under us, so `onended` does not fire. Marks it ended and wakes the context.
   */
  releaseIfStalled(now = Date.now()): boolean {
    if (!this.isPlaying || now < this.expectedEndAt + 1500) return false;
    for (const src of this.activeSources) {
      try {
        src.stop();
        src.disconnect();
      } catch {}
    }
    this.activeSources.clear();
    this.scheduledTime = 0;
    this.isPlaying = false;
    if (this.audioContext?.state !== "running") void this.audioContext?.resume();
    this.onPlaybackChange?.(false);
    this.onVolumeChange?.(0);
    return true;
  }

  resetTurn() {
    if (!this.isPlaying) {
      this.scheduledTime = 0;
    }
  }

  /**
   * ChatGPT-Grade Instant De-Clicked Barge-In
   * Ramps down gain over 15ms to prevent pops/clicks, stops all pending buffers,
   * without destroying or recreating the AudioContext.
   */
  interrupt() {
    if (this.audioContext && this.masterGain) {
      const now = this.audioContext.currentTime;
      try {
        // Quick 15ms exponential micro-fade to eliminate clicks
        this.masterGain.gain.setValueAtTime(this.masterGain.gain.value, now);
        this.masterGain.gain.linearRampToValueAtTime(0.0001, now + 0.015);
      } catch {}

      setTimeout(() => {
        for (const src of this.activeSources) {
          try {
            src.stop();
            src.disconnect();
          } catch {}
        }
        this.activeSources.clear();
        this.scheduledTime = 0;
        if (this.masterGain && this.audioContext) {
          this.masterGain.gain.setValueAtTime(1.0, this.audioContext.currentTime);
        }
      }, 18);
    } else {
      this.activeSources.clear();
      this.scheduledTime = 0;
    }

    this.isPlaying = false;
    this.onPlaybackChange?.(false);
    this.onVolumeChange?.(0);
  }

  stop() {
    this.interrupt();
    if (this.audioContext && this.audioContext.state !== "closed") {
      void this.audioContext.close();
      this.audioContext = null;
      this.masterGain = null;
    }
  }
}
