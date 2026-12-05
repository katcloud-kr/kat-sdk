// Logs and OpenTelemetry traces for voice calls. Used by voice.js and voice-pipeline.js.
//
// Logs: pass `logger` to MediaStreamServer (console, pino, ... anything with debug/info/warn), or set
// KATCLOUD_DEBUG=1 (or =info) to print to stderr. INFO has the start and end of each call, tool calls,
// hang-ups and transfers; DEBUG adds what the caller said and what was spoken.
//
// Traces: when @opentelemetry/api is installed, each call gets a `katcloud.call` span with
// `katcloud.tool` and `katcloud.turn` spans inside it. Nothing is sent until your program sets up the
// OpenTelemetry SDK. Phone numbers, tool arguments and what was said are kept out of spans.

let otel = null;
try {
  otel = await import('@opentelemetry/api'); // optional
} catch {}

const LEVELS = { debug: 10, info: 20, warn: 30 };

function envLogger() {
  const setting = (process.env.KATCLOUD_DEBUG || '').toLowerCase();
  if (!setting || setting === '0' || setting === 'false') return null;
  const min = LEVELS[setting] ?? LEVELS.debug;
  const at = (level) => (message) => {
    if (LEVELS[level] >= min) console.error(`[katcloud ${level}] ${message}`);
  };
  return { debug: at('debug'), info: at('info'), warn: at('warn') };
}

const NO_SPAN = { set() {}, error() {} };

function wrap(span) {
  return {
    set(key, value) {
      if (value !== undefined && value !== null) span.setAttribute(`katcloud.${key}`, value);
    },
    error(error) {
      if (error instanceof Error) span.recordException(error);
      span.setStatus({ code: otel.SpanStatusCode.ERROR, message: String(error?.message ?? error).slice(0, 200) });
    },
  };
}

const prefixed = (attributes) =>
  Object.fromEntries(
    Object.entries(attributes)
      .filter(([, v]) => v !== undefined && v !== null && v !== '')
      .map(([k, v]) => [`katcloud.${k}`, v]),
  );

/** Logs and spans for one call. Every call has one, as `call._trace`. */
export class CallTrace {
  constructor(call, logger) {
    this.call = call;
    this.logger = logger === undefined ? envLogger() : logger;
    this.span = null;
    this.started = null;
  }

  get label() {
    return `call ${this.call.callId || this.call.streamId || '?'}`;
  }

  _log(level, message) {
    const fn = this.logger?.[level];
    if (typeof fn === 'function') fn.call(this.logger, `${this.label}: ${message}`);
  }

  _parent() {
    const active = otel.context.active();
    if (!this.span) return active;
    const current = otel.trace.getSpan(active)?.spanContext();
    if (current && otel.trace.isSpanContextValid(current) && current.traceId === this.span.spanContext().traceId) return active;
    return otel.trace.setSpan(active, this.span);
  }

  start() {
    this.started = Date.now();
    if (otel) {
      const { callId, streamId, direction, codec, isTest } = this.call;
      this.span = otel.trace.getTracer('katcloud').startSpan('katcloud.call', {
        kind: otel.SpanKind.SERVER,
        attributes: prefixed({ call_id: callId, stream_id: streamId, direction, codec, test: Boolean(isTest) }),
      });
    }
    this._log('info', `started (${this.call.direction || '-'}, ${this.call.codec})`);
  }

  /** Run fn with the call span as the active span. */
  active(fn) {
    if (!this.span) return fn();
    return otel.context.with(otel.trace.setSpan(otel.context.active(), this.span), fn);
  }

  finish(error) {
    const seconds = ((Date.now() - (this.started ?? Date.now())) / 1000).toFixed(1);
    if (error) this._log('warn', `handler failed after ${seconds}s: ${error?.message ?? error}`);
    else this._log('info', `ended after ${seconds}s`);
    if (this.span) {
      // "bridged:request", "failed:NO_TARGET_ANSWERED", ...: never a phone number
      if (this.call.transferResult) this.span.setAttribute('katcloud.transfer_result', this.call.transferResult);
      if (error) wrap(this.span).error(error);
      this.span.end();
      this.span = null;
    }
  }

  /** Run fn(span) inside a child span of the call (or with a no-op span, without OpenTelemetry). */
  async inSpan(name, attributes, fn) {
    if (!otel) return fn(NO_SPAN);
    const tracer = otel.trace.getTracer('katcloud');
    return tracer.startActiveSpan(name, { attributes: prefixed(attributes) }, this._parent(), async (span) => {
      try {
        return await fn(wrap(span));
      } finally {
        span.end();
      }
    });
  }

  /** Something that happened at one moment: a log line, and an event on the call span. */
  event(name, attributes = {}, level = 'info') {
    if (this.logger) {
      const details = Object.entries(attributes)
        .filter(([, v]) => v !== undefined && v !== null)
        .map(([k, v]) => `${k}=${v}`)
        .join(' ');
      this._log(level, details ? `${name} ${details}` : name);
    }
    this.span?.addEvent(name, prefixed(attributes));
  }

  debug(message) {
    this._log('debug', message);
  }
}

/** The call's trace, made on first use (calls built by hand in tests have none yet). */
export function traceOf(call) {
  call._trace ??= new CallTrace(call);
  return call._trace;
}
