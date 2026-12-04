// Type declarations for @katcloud/sdk/voice
import type { Server } from 'node:http';

export declare const SAMPLE_RATE: 8000;
export declare const FRAME_BYTES: 160;

export declare class WebSocketClosed extends Error {
  code: number;
  constructor(code?: number);
}

export declare class WebSocketConnection {
  closed: boolean;
  closeCode: number | null;
  /** Next message: string for text, Buffer for binary. Rejects with WebSocketClosed at the end. */
  recv(): Promise<string | Buffer>;
  /** Returns false when the connection is closed. */
  send(message: string | Uint8Array): boolean;
  close(code?: number): void;
}

export declare function connectWebSocket(
  url: string,
  opts?: { headers?: Record<string, string>; timeoutMs?: number; tls?: Record<string, any> },
): Promise<WebSocketConnection>;

export declare function createWebSocketServer(
  opts: { tls?: Record<string, any>; check?: (req: any) => number | void },
  onConnection: (ws: WebSocketConnection, req: any) => void,
): Server;

export declare function ulawToPcm16(data: Uint8Array): Buffer;
export declare function pcm16ToUlaw(pcm: Uint8Array): Buffer;
export declare function alawToPcm16(data: Uint8Array): Buffer;
export declare function pcm16ToAlaw(pcm: Uint8Array): Buffer;
export declare function resamplePcm16(pcm: Uint8Array, fromRate: number, toRate: number): Buffer;

export type StreamEventType =
  | 'media'
  | 'dtmf'
  | 'mark'
  | 'transfer.ringing'
  | 'transfer.answered'
  | 'transfer.failed'
  | 'stop'
  | (string & {});

export declare class StreamEvent {
  type: StreamEventType;
  /** The full message from KAT Cloud. */
  data: Record<string, any>;
  /** Base64 audio as received (`media` only). */
  payload: string | null;
  /** Caller audio for `media`: raw G.711 in the call's codec. */
  readonly audio: Buffer;
  readonly digit: string | null;
  readonly name: string | null;
}

export type TransferTarget = string | { number: string; timeoutSec?: number };

export declare class Call implements AsyncIterable<StreamEvent> {
  start: Record<string, any>;
  headers: Record<string, any>;
  streamId: string;
  callId: string;
  accountId: string;
  direction: 'inbound' | 'outbound' | null;
  from: string | null;
  to: string | null;
  customParameters: Record<string, any>;
  codec: 'PCMU' | 'PCMA';
  ended: boolean;
  readonly isTest: boolean;
  [Symbol.asyncIterator](): AsyncIterator<StreamEvent>;
  audio(): AsyncGenerator<Buffer>;
  pcm16(): AsyncGenerator<Buffer>;
  sendAudio(audio: Uint8Array): boolean;
  sendAudioBase64(payload: string): boolean;
  sendPcm16(pcm: Uint8Array, sampleRate?: number): boolean;
  mark(name: string): boolean;
  clear(): boolean;
  sendDtmf(digits: string): boolean;
  transfer(targets: TransferTarget | TransferTarget[], opts?: { onFail?: 'hangup' | 'resume' }): boolean;
  hangup(): void;
}

export type CallHandler = (call: Call) => Promise<any> | any;

export declare class MediaStreamServer {
  port: number;
  constructor(
    handler: CallHandler,
    opts?: {
      host?: string;
      port?: number;
      path?: string;
      /** Webhook signing secret (`whsec_...`). Unsigned connections are refused when set. */
      secret?: string | string[];
      toleranceSeconds?: number;
      /** `{ key, cert }` to serve wss:// directly. */
      tls?: Record<string, any>;
      onError?: (error: any) => void;
      /** Where to log calls, tools, hang-ups (console, pino, ...). Unset: KATCLOUD_DEBUG=1 prints to stderr. */
      logger?: { debug?: (message: string) => void; info?: (message: string) => void; warn?: (message: string) => void } | null;
    },
  );
  start(): Promise<this>;
  close(): Promise<void>;
}

type OnEvent = (call: Call, event: Record<string, any>) => any;

/** A function the voice model may call during the call. */
export interface VoiceTool {
  name: string;
  description?: string;
  /** JSON schema of the arguments. Defaults to no arguments. */
  parameters?: Record<string, any>;
  /** Return text or any JSON value; it is given back to the model. Errors are reported to the model. */
  handler: (args: Record<string, any>, call: Call) => any;
}

export declare function openaiRealtime(opts: {
  apiKey: string;
  instructions: string;
  model?: string;
  voice?: string;
  greeting?: string;
  session?: Record<string, any>;
  url?: string;
  onEvent?: OnEvent;
  /** Let the model end the call with a `hang_up` tool (default true). */
  hangup?: boolean;
  /** Numbers the model may hand the call to (`transfer_call` tool, inbound calls only). */
  transferTo?: TransferTarget[];
  /** Your own functions the model may call. The handler's return value goes back to the model. */
  tools?: VoiceTool[];
}): CallHandler;

export declare function geminiLive(opts: {
  apiKey: string;
  instructions: string;
  model?: string;
  voice?: string;
  greeting?: string;
  setup?: Record<string, any>;
  url?: string;
  onEvent?: OnEvent;
  /** Let the model end the call with a `hang_up` tool (default true). */
  hangup?: boolean;
  /** Numbers the model may hand the call to (`transfer_call` tool, inbound calls only). */
  transferTo?: TransferTarget[];
  /** Your own functions the model may call. The handler's return value goes back to the model. */
  tools?: VoiceTool[];
}): CallHandler;

export declare function elevenlabsAgent(opts: {
  agentId: string;
  apiKey?: string;
  instructions?: string;
  greeting?: string;
  init?: Record<string, any>;
  url?: string;
  signedUrlEndpoint?: string;
  onEvent?: OnEvent;
  /** Hang up after the agent's last words when it ends the conversation; also handles a `hang_up` client tool. */
  hangup?: boolean;
  /** Numbers for a `transfer_call` client tool defined on the agent (inbound calls only). */
  transferTo?: TransferTarget[];
  /** Handlers for the client tools defined on the agent in ElevenLabs, matched by name. */
  tools?: VoiceTool[];
}): CallHandler;

export declare function deepgramAgent(opts: {
  apiKey: string;
  instructions: string;
  greeting?: string;
  listen?: Record<string, any>;
  think?: Record<string, any>;
  speak?: Record<string, any>;
  settings?: Record<string, any>;
  url?: string;
  keepAliveMs?: number;
  onEvent?: OnEvent;
  /** Let the model end the call with a `hang_up` tool (default true). */
  hangup?: boolean;
  /** Numbers the model may hand the call to (`transfer_call` tool, inbound calls only). */
  transferTo?: TransferTarget[];
  /** Your own functions the model may call. The handler's return value goes back to the model. */
  tools?: VoiceTool[];
}): CallHandler;

// ---- Assembled agents: speech-to-text + text model + text-to-speech

/** A speech or model service answered with an error. */
export declare class VoiceServiceError extends Error {
  status: number;
  body: string;
}

/** Speech-to-text part of a pipeline. */
export interface SpeechToText {
  connect(call: Call): Promise<{
    send(audio: Buffer): any;
    events(): AsyncIterable<['speech_started'] | ['transcript', string]>;
    close(): any;
  }>;
}

/** Text model part of a pipeline. Messages use the OpenAI chat format. */
export interface TextModel {
  stream(
    messages: Record<string, any>[],
    tools: { name: string; description: string; parameters: Record<string, any> }[],
    signal: AbortSignal,
  ): AsyncIterable<['text', string] | ['tool_calls', { id: string; name: string; arguments: string }[]]>;
}

/** Text-to-speech part of a pipeline. Yields G.711 audio in the call's codec. */
export interface TextToSpeech {
  stream(text: string, call: Call, signal: AbortSignal): AsyncIterable<Buffer>;
}

export declare function openaiStt(opts: {
  apiKey: string;
  model?: string;
  /** Default 'ko'. Pass null to let the service detect it. */
  language?: string | null;
  /** Silence that ends the caller's turn. Default 500. */
  silenceMs?: number;
  session?: Record<string, any>;
  url?: string;
}): SpeechToText;

export declare function deepgramStt(opts: {
  apiKey: string;
  model?: string;
  language?: string | null;
  silenceMs?: number;
  params?: Record<string, any>;
  url?: string;
}): SpeechToText;

/** Any service with an OpenAI-compatible `/chat/completions` endpoint; `baseUrl` selects it. */
export declare function openaiChat(opts: {
  apiKey: string;
  model?: string;
  baseUrl?: string;
  options?: Record<string, any>;
  headers?: Record<string, string>;
}): TextModel;

/**
 * Claude, through the official `@anthropic-ai/sdk` package (install it next to this one).
 * Without `apiKey` it reads ANTHROPIC_API_KEY. `effort` is 'low' unless set; null leaves it out.
 */
export declare function anthropicChat(opts?: {
  apiKey?: string;
  model?: string;
  maxTokens?: number;
  effort?: 'low' | 'medium' | 'high' | 'xhigh' | 'max' | null;
  options?: Record<string, any>;
  client?: any;
}): TextModel;

/** Deepgram Aura; speech arrives as G.711 at 8 kHz. `model` picks the voice and language. */
export declare function deepgramTts(opts: {
  apiKey: string;
  model?: string;
  options?: Record<string, any>;
  baseUrl?: string;
}): TextToSpeech;

/** Google Cloud Text-to-Speech in the call's codec; `voice` such as 'ko-KR-Chirp3-HD-Aoede'. */
export declare function googleTts(opts: {
  apiKey?: string;
  accessToken?: string | (() => string | Promise<string>);
  project?: string;
  language?: string;
  voice?: string;
  options?: Record<string, any>;
  url?: string;
}): TextToSpeech;

export declare function openaiTts(opts: {
  apiKey: string;
  model?: string;
  voice?: string;
  instructions?: string;
  baseUrl?: string;
}): TextToSpeech;

export declare function elevenlabsTts(opts: {
  apiKey: string;
  voiceId: string;
  model?: string;
  options?: Record<string, any>;
  baseUrl?: string;
}): TextToSpeech;

export type PipelineEvent =
  | { type: 'transcript'; text: string }
  | { type: 'speech'; text: string }
  | { type: 'tool_call'; name: string; arguments: string }
  | { type: 'error'; error: any };

/**
 * Call handler assembled from speech-to-text, a text model and text-to-speech. The greeting and every
 * reply are spoken word for word; the caller can interrupt.
 */
export declare function pipeline(opts: {
  stt: SpeechToText;
  llm: TextModel;
  tts: TextToSpeech;
  instructions: string;
  greeting?: string;
  tools?: VoiceTool[];
  hangup?: boolean;
  transferTo?: TransferTarget[];
  onEvent?: (call: Call, event: PipelineEvent) => any;
  maxToolRounds?: number;
}): CallHandler;

// ---- Tools from an MCP server

export declare class McpError extends Error {}

/**
 * Fetch the tools of an MCP server (streamable HTTP) for use as `tools`. Call it once at startup.
 * `only` keeps just the named tools: a voice model works best with a handful of tools.
 */
export declare function mcpTools(
  url: string,
  opts?: { headers?: Record<string, string>; only?: string[]; timeoutMs?: number },
): Promise<VoiceTool[]>;
