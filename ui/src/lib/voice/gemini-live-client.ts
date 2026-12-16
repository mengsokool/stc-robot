/**
 * Gemini Multimodal Live API Client for Browser
 */

export interface ToolDeclaration {
  name: string;
  description: string;
  parameters: {
    type: string;
    properties: Record<string, unknown>;
    required?: string[];
  };
}

export interface LiveClientConfig {
  wsUrl: string;
  model: string;
  voiceName?: string;
  temperature?: number;
  systemInstruction?: string;
  tools?: ToolDeclaration[];
  /** Server-side voice activity detection / barge-in settings (Live API `realtimeInputConfig`). */
  realtimeInputConfig?: Record<string, unknown>;
  onOpen?: () => void;
  onClose?: (event: CloseEvent) => void;
  onError?: (err: Event | Error) => void;
  onAudioData?: (base64Audio: string) => void;
  onTextData?: (text: string) => void;
  /** Text of what the agent is saying, in pieces as it speaks (turns on output transcription). */
  onOutputTranscript?: (text: string) => void;
  /** Text of what the visitor said, in pieces (turns on input transcription). */
  onInputTranscript?: (text: string) => void;
  onToolCall?: (call: { id: string; name: string; args: Record<string, unknown> }) => void;
  /** Gemini dropped these calls (the visitor spoke over them); their results must not be sent. */
  onToolCallCancelled?: (ids: string[]) => void;
  onInterrupted?: () => void;
  onTurnComplete?: () => void;
}

export class GeminiLiveClient {
  private ws: WebSocket | null = null;
  private config: LiveClientConfig;
  private isConnected = false;
  private isSetupComplete = false;

  constructor(config: LiveClientConfig) {
    this.config = config;
  }

  connect() {
    console.log("[GeminiLive] Opening WebSocket to:", this.config.wsUrl.replace(/(key|access_token)=([^&]+)/, "$1=HIDDEN"));
    this.ws = new WebSocket(this.config.wsUrl);

    this.ws.onopen = () => {
      console.log("[GeminiLive] Connected to WebSocket, sending setup...");
      this.isConnected = true;
      this.sendSetup();
    };

    this.ws.onclose = (event) => {
      console.log("[GeminiLive] WebSocket closed:", event.code, event.reason);
      this.isConnected = false;
      this.isSetupComplete = false;
      this.config.onClose?.(event);
    };

    this.ws.onerror = (event) => {
      console.error("[GeminiLive] WebSocket error:", event);
      this.config.onError?.(event);
    };

    this.ws.onmessage = async (event) => {
      let rawText = "";
      if (typeof event.data === "string") {
        rawText = event.data;
      } else if (event.data instanceof Blob) {
        rawText = await event.data.text();
      } else if (event.data instanceof ArrayBuffer) {
        rawText = new TextDecoder().decode(event.data);
      }
      this.handleMessage(rawText);
    };
  }

  private sendSetup() {
    if (!this.ws) return;

    const setupMsg: Record<string, unknown> = {
      setup: {
        model: this.config.model,
        generationConfig: {
          responseModalities: ["AUDIO"],
          temperature: this.config.temperature ?? 0.2,
          speechConfig: {
            voiceConfig: {
              prebuiltVoiceConfig: {
                voiceName: this.config.voiceName || "Kore"
              }
            }
          }
        },
        contextWindowCompression: {
          slidingWindow: {}
        }
      }
    };

    if (this.config.onOutputTranscript) {
      (setupMsg.setup as Record<string, unknown>).outputAudioTranscription = {};
    }
    if (this.config.onInputTranscript) {
      (setupMsg.setup as Record<string, unknown>).inputAudioTranscription = {};
    }

    if (this.config.systemInstruction) {
      (setupMsg.setup as Record<string, unknown>).systemInstruction = {
        parts: [{ text: this.config.systemInstruction }]
      };
    }

    if (this.config.realtimeInputConfig) {
      (setupMsg.setup as Record<string, unknown>).realtimeInputConfig = this.config.realtimeInputConfig;
    }

    if (this.config.tools && this.config.tools.length > 0) {
      (setupMsg.setup as Record<string, unknown>).tools = [
        {
          functionDeclarations: this.config.tools
        }
      ];
    }

    this.ws.send(JSON.stringify(setupMsg));
  }

  private handleMessage(data: string) {
    if (!data) return;

    try {
      const msg = JSON.parse(data);

      if (msg.setupComplete) {
        console.log("[GeminiLive] Setup complete from server!");
        this.isSetupComplete = true;
        this.config.onOpen?.();
        return;
      }

      // Barge-in / Interruption notification
      if (msg.serverContent?.interrupted) {
        console.log("[GeminiLive] Interrupted");
        this.config.onInterrupted?.();
      }

      // Check model audio / text parts
      const parts = msg.serverContent?.modelTurn?.parts;
      if (parts && Array.isArray(parts)) {
        for (const part of parts) {
          if (part.inlineData?.data && part.inlineData.mimeType?.startsWith("audio/")) {
            this.config.onAudioData?.(part.inlineData.data);
          }
          if (part.text) {
            console.log("[GeminiLive] AI thought/text:", part.text);
            this.config.onTextData?.(part.text);
          }
        }
      }

      const heard = msg.serverContent?.inputTranscription?.text;
      if (typeof heard === "string" && heard) {
        this.config.onInputTranscript?.(heard);
      }

      const spoken = msg.serverContent?.outputTranscription?.text;
      if (typeof spoken === "string" && spoken) {
        this.config.onOutputTranscript?.(spoken);
      }

      // Check tool call from server
      const toolCall = msg.toolCall;
      if (toolCall?.functionCalls && Array.isArray(toolCall.functionCalls)) {
        for (const call of toolCall.functionCalls) {
          console.log("[GeminiLive] Tool call:", call.name, call.args);
          this.config.onToolCall?.({
            id: call.id,
            name: call.name,
            args: call.args || {}
          });
        }
      }

      const cancelledIds = msg.toolCallCancellation?.ids;
      if (Array.isArray(cancelledIds)) {
        console.log("[GeminiLive] Tool calls cancelled:", cancelledIds);
        this.config.onToolCallCancelled?.(cancelledIds);
      }

      if (msg.serverContent?.turnComplete) {
        this.config.onTurnComplete?.();
      }
    } catch (e) {
      console.error("[GeminiLive] Parse error:", e, data);
    }
  }

  sendAudioChunk(base64PCM16: string) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || !this.isSetupComplete) {
      return;
    }

    const msg = {
      realtimeInput: {
        audio: {
          mimeType: "audio/pcm;rate=16000",
          data: base64PCM16
        }
      }
    };

    this.ws.send(JSON.stringify(msg));
  }

  /**
   * The mic stream paused (the visitor stopped talking): Gemini answers what it heard right
   * away instead of waiting for silence we don't send.
   * Never signal this with an empty clientContent turn: that interrupts Gemini, which throws
   * away the audio it has not processed yet and cancels tool calls that are running.
   */
  sendAudioStreamEnd() {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || !this.isSetupComplete) {
      return;
    }

    const msg = {
      realtimeInput: {
        audioStreamEnd: true
      }
    };

    this.ws.send(JSON.stringify(msg));
  }

  sendTextMessage(text: string) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || !this.isSetupComplete) {
      return;
    }

    const msg = {
      realtimeInput: {
        text
      }
    };

    this.ws.send(JSON.stringify(msg));
  }

  /**
   * Triggers proactive initial greeting from the agent upon presence detection.
   */
  sendInitialGreeting(promptText?: string) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || !this.isSetupComplete) {
      return;
    }

    const defaultPrompt =
      "[System Note: ผู้มาเยือนเพิ่งเดินมาหยุดตรงหน้าและกำลังมองมาที่คุณ ทักทายทันทีด้วยประโยคนี้ตรงตัว ห้ามเปลี่ยนคำหรือเพิ่มอะไร แล้วรอฟังผู้มาเยือน: \"สวัสดีค่ะ น้องพริมยินดีให้บริการ อยากทราบข้อมูลอะไรถามน้องพริมได้นะคะ\"]";

    const msg = {
      clientContent: {
        turns: [
          {
            role: "user",
            parts: [{ text: promptText || defaultPrompt }],
          },
        ],
        turnComplete: true,
      },
    };

    this.ws.send(JSON.stringify(msg));
  }

  /** A still picture for the model to look at (robot_look): sent as one video frame. */
  sendImage(base64Jpeg: string, mimeType = "image/jpeg") {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || !this.isSetupComplete) return;
    this.ws.send(JSON.stringify({ realtimeInput: { video: { data: base64Jpeg, mimeType } } }));
  }

  sendToolResponse(functionResponses: Array<{ id: string; name: string; response: Record<string, unknown> }>) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;

    const msg = {
      toolResponse: {
        functionResponses: functionResponses.map((r) => ({
          id: r.id,
          name: r.name,
          response: { output: r.response }
        }))
      }
    };

    this.ws.send(JSON.stringify(msg));
  }

  disconnect() {
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
    this.isConnected = false;
    this.isSetupComplete = false;
  }
}
