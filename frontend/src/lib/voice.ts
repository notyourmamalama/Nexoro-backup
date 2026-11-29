/**
 * Browser voice for the Lead Agent workspace, using the Web Speech API that the browser itself
 * provides (no Nexoro provider, no keys). It is REAL when the browser supports it and an honest
 * error otherwise: nothing is simulated. In Chrome and Edge the browser sends the audio to its own
 * speech service; the UI says so.
 */

type RecognitionEvent = {
  resultIndex: number;
  results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>;
};
type Recognition = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: RecognitionEvent) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
};
type RecognitionCtor = new () => Recognition;

function ctor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    SpeechRecognition?: RecognitionCtor;
    webkitSpeechRecognition?: RecognitionCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export const canListen = (): boolean => ctor() !== null;
export const canSpeak = (): boolean => typeof window !== "undefined" && "speechSynthesis" in window;

/** Plain-language reasons for the recognizer's error codes. */
export function explainVoiceError(code: string): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone access was blocked. Allow the microphone for this site and try again.";
    case "no-speech":
      return "No speech was heard. Try again and speak after the microphone turns on.";
    case "audio-capture":
      return "No microphone was found on this device.";
    case "network":
      return "The browser's speech service could not be reached (it needs an internet connection).";
    default:
      return `Voice input stopped (${code}).`;
  }
}

export type Listener = { stop(): void };

/** Start listening. `onText` gets the running transcript; `onDone` fires once with the final text. */
export function listen(
  onText: (text: string) => void,
  onDone: (finalText: string) => void,
  onError: (message: string) => void,
): Listener | null {
  const Recognition = ctor();
  if (!Recognition) return null;
  const rec = new Recognition();
  rec.lang = navigator.language || "en-US";
  rec.interimResults = true;
  rec.continuous = false;
  let finalText = "";
  let failed = false;
  rec.onresult = (e) => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const piece = e.results[i][0].transcript;
      if (e.results[i].isFinal) finalText += piece;
      else interim += piece;
    }
    onText((finalText + interim).trim());
  };
  rec.onerror = (e) => {
    failed = true;
    onError(explainVoiceError(e.error));
  };
  rec.onend = () => {
    if (!failed) onDone(finalText.trim());
  };
  try {
    rec.start();
  } catch {
    onError("Voice input could not start. Is another tab using the microphone?");
    return null;
  }
  return { stop: () => rec.stop() };
}

export function speak(text: string): void {
  if (!canSpeak()) return;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(text));
}

export function stopSpeaking(): void {
  if (canSpeak()) window.speechSynthesis.cancel();
}
