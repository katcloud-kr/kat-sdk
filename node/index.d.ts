// Type declarations for @katcloud/sdk. Shapes follow the doc examples; every field is optional
// because the docs show examples, not guarantees.

export declare const VERSION: string;
export declare const DEFAULT_BASE_URL: string;
export declare const TIMESTAMP_HEADER: 'X-Webhook-Timestamp';
export declare const SIGNATURE_HEADER: 'X-Webhook-Signature';
export declare const DEFAULT_TOLERANCE_SECONDS: number;

export declare class KatError extends Error {
  constructor(status: number, code: string | null, message: string, errors?: any[], body?: any);
  /** HTTP status; 0 for network failures. */
  status: number;
  /** KAT error code, e.g. "AU017", "AG011", "GR047". null when the body had none. */
  code: string | null;
  /** Per-field reasons, e.g. `[{ field: "url", reason: "..." }]`. */
  errors: Array<{ field?: string; reason?: string; [k: string]: any }>;
  body: any;
  static fromResponse(httpStatus: number, body: any): KatError;
}

export declare class WebhookSignatureError extends Error {}

export interface KatClientOptions {
  /** Defaults to env KATCLOUD_API_KEY. */
  apiKey?: string;
  /** Defaults to env KATCLOUD_BASE_URL or https://studio-gateway.zerocall.kr */
  baseUrl?: string;
  timeoutMs?: number;
  fetch?: typeof fetch;
}

export interface AuthCheck { apiKeyId?: number; userId?: number; name?: string; groupIdList?: number[] }

export interface Group {
  id?: number;
  title?: string;
  phoneNumber?: string;
  channelId?: number;
  status?: 'ACTIVE' | 'INACTIVE' | 'PENDING' | string;
  recordingEnabled?: boolean;
  createdAt?: string;
}

export interface AvailableNumber { isAvailable?: boolean; phoneNumber?: string }
export interface Channel { id?: number; phoneNumber?: string; displayName?: string; isPrimary?: boolean }

export interface MessageSendResult {
  id?: string;
  content?: string;
  subject?: string;
  imageList?: string[];
  externalMessageId?: string;
  fromPhoneNumber?: string;
  toPhoneNumber?: string;
  sendStatus?: 'SUCCESS' | 'FAILED' | string;
  chatType?: 'SMS' | 'LMS' | 'MMS' | 'RCS' | 'KAKAO' | string;
  /** Success when 4100, 6600 or 7000. */
  resultStatus?: string;
  resultMessage?: string;
  createdAt?: string;
}

export interface SttLine { role?: string; text?: string; timestamp?: number }
export interface RecordingFile { url?: string; expiresAt?: string; contentLength?: number; contentType?: string }

export interface CallHistory {
  callHistoryId?: string;
  fromNumber?: string;
  toNumber?: string;
  isInbound?: boolean;
  status?: 'ANSWERED' | 'MISSED' | 'REJECTED' | 'UNKNOWN' | string;
  tag?: 'AI' | 'DIRECT' | 'AI_TO_DIRECT' | 'UNKNOWN' | string;
  duration?: number;
  summary?: string;
  sttAI?: SttLine[];
  sttDirect?: SttLine[];
  recordingAI?: RecordingFile;
  recordingDirect?: RecordingFile;
  isRecorded?: boolean;
  channelId?: number;
  groupId?: number;
  createdAt?: string;
  updatedAt?: string;
  [k: string]: any;
}

export interface CallHistoryPage { data?: CallHistory[]; total?: number; offset?: number; limit?: number }

export interface ListCallHistoryParams {
  groupId: number;
  channelId?: number;
  phoneNumber?: string;
  keyword?: string;
  /** ISO 8601. Do not combine with offset. */
  updatedAfter?: string;
  offset?: number;
  /** Max 100. */
  limit?: number;
}

export interface Agent {
  id?: number;
  groupId?: number;
  name?: string;
  direction?: 'INBOUND' | 'OUTBOUND';
  prompt?: string;
  status?: 'ACTIVE' | 'DISABLED';
  context?: string | null;
  greeting?: string | null;
  voice?: string | null;
  language?: string | null;
  liveModel?: string | null;
  maxCallSeconds?: number | null;
  aiInterruptionEnabled?: boolean | null;
  version?: number;
  createdAt?: string;
  updatedAt?: string;
  [k: string]: any;
}

/**
 * TODO: REST response not documented field-by-field; keys taken from the AI_OUTBOUND webhook payload.
 */
export interface AiOutboundCall {
  requestId?: string;
  callHistoryId?: string;
  status?: 'COMPLETED' | 'NO_ANSWER' | 'BUSY' | 'REJECTED' | 'CANCELED' | 'FAILED' | string;
  endReason?: string;
  answered?: boolean;
  answeredAt?: string;
  endedAt?: string;
  durationSeconds?: number;
  analysisStatus?: 'NOT_APPLICABLE' | 'PENDING' | 'READY' | 'PARTIAL' | 'FAILED' | string;
  settlementStatus?: 'PENDING' | 'SETTLED' | 'WAIVED' | string;
  [k: string]: any;
}

export type WebhookEventType =
  | 'MESSAGE_RECEIVED'
  | 'SEND_RESULT'
  | 'CALL_RECEIVED'
  | 'CALL_COMPLETED'
  | 'INTAKE'
  | 'AI_OUTBOUND';

export interface Webhook { id?: number; eventType?: WebhookEventType | string; url?: string; createdAt?: string; updatedAt?: string }
export interface WebhookTestResult { success?: boolean; statusCode?: number; responseTime?: number; error?: string | null }
export interface WebhookSecret { secret?: string }

export interface WebhookEvent<T = Record<string, any>> {
  eventId: string;
  eventType: WebhookEventType | string;
  timestamp: string;
  data: T;
  isTest?: boolean;
}

export interface RequestOptions {
  query?: Record<string, any>;
  body?: any;
  headers?: Record<string, string>;
  rawBody?: any;
}

export declare class KatClient {
  constructor(options?: KatClientOptions);
  apiKey: string;
  baseUrl: string;
  timeoutMs: number;
  request<T = any>(method: string, path: string, opts?: RequestOptions): Promise<T>;

  authCheck(): Promise<AuthCheck>;

  listGroups(): Promise<Group[]>;
  /** TODO: bare id or `{ groupId }` depending on server; raw value returned. */
  createGroup(params?: { groupTitle?: string; phoneNumber?: string; plan?: 'ECHO' | 'BASIC' | 'BUSINESS' | 'PRO' }): Promise<number | { groupId: number } | any>;
  deleteGroup(groupId: number): Promise<void>;
  checkAvailableNumber(): Promise<AvailableNumber>;
  listChannels(groupId: number): Promise<Channel[]>;

  /** Returns chatId (string) — or `{ chatId }` per the older Studio doc. */
  sendMessage(params: { to: string; content: string; from: string; subject?: string; imageList?: string[] }): Promise<string | { chatId: string } | any>;
  getMessageResult(chatId: string): Promise<MessageSendResult>;
  uploadMedia(files: Array<Blob | { name: string; data: Uint8Array | ArrayBuffer; type?: string }>): Promise<{ urls: string[] }>;

  listCallHistory(params: ListCallHistoryParams): Promise<CallHistoryPage>;
  getCallHistory(callHistoryId: string, groupId: number): Promise<CallHistory>;

  listAgents(groupId: number, filter?: { direction?: 'INBOUND' | 'OUTBOUND'; status?: 'ACTIVE' | 'DISABLED' }): Promise<Agent[]>;
  getAgent(groupId: number, agentId: number): Promise<Agent>;

  /** TODO: body fields undocumented; passed through. Places a real, billable call. */
  createAiOutboundCall(groupId: number, body: Record<string, any>, opts?: { idempotencyKey?: string }): Promise<AiOutboundCall | any>;
  getAiOutboundCall(groupId: number, requestId: string): Promise<AiOutboundCall>;
  listAiOutboundCalls(groupId: number, page?: { cursor?: string; limit?: number }): Promise<any>;
  terminateAiOutboundCall(groupId: number, requestId: string, body?: Record<string, any>): Promise<any>;

  listWebhooks(): Promise<Webhook[]>;
  createWebhook(eventType: WebhookEventType, url: string): Promise<Webhook>;
  updateWebhook(webhookId: number, url: string): Promise<any>;
  deleteWebhook(webhookId: number): Promise<void>;
  testWebhook(webhookId: number): Promise<WebhookTestResult>;
  getWebhookSecret(): Promise<WebhookSecret>;
  rotateWebhookSecret(): Promise<WebhookSecret>;
}

export declare function computeSignature(secret: string, timestamp: string | number, rawBody: string | Uint8Array): string;

export declare function verifyWebhookSignature(params: {
  rawBody: string | Uint8Array;
  timestamp?: string | null;
  signature?: string | null;
  /** Full `whsec_...` string; pass an array while rotating. */
  secret: string | string[];
  toleranceSeconds?: number;
  /** Unix seconds; defaults to now. */
  now?: number;
}): boolean;

export declare function constructWebhookEvent<T = Record<string, any>>(
  rawBody: string | Uint8Array,
  headers: Record<string, any> | Headers,
  secret: string | string[],
  opts?: { toleranceSeconds?: number; now?: number },
): WebhookEvent<T>;

export default KatClient;
