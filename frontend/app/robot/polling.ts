type PollOptions<T> = {
  request: (signal: AbortSignal) => Promise<T>;
  interval: number;
  timeout: number;
  onData: (data: T) => void;
  onError: (error: unknown) => void;
};

// Schedule from request start, with at most one in-flight request per resource.
export function startRobotPolling<T>({ request, interval, timeout, onData, onError }: PollOptions<T>) {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController;
  async function run() {
    const started = Date.now();
    controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(new DOMException("Request timed out", "TimeoutError")), timeout);
    try {
      const result = await request(controller.signal);
      if (!stopped) { controller.signal.throwIfAborted(); onData(result); }
    } catch (error) {
      if (!stopped) onError(error);
    } finally {
      clearTimeout(deadline);
      if (!stopped) timer = setTimeout(run, Math.max(0, interval - (Date.now() - started)));
    }
  }
  void run();
  return () => { stopped = true; clearTimeout(timer); controller?.abort(); };
}
