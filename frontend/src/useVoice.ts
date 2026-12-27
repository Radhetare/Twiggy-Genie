import { useCallback, useEffect, useRef, useState } from "react";

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  0: { transcript: string };
}

interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<SpeechRecognitionResultLike>;
}

interface SpeechRecognitionLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function getRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function stripMarkdownForSpeech(text: string): string {
  return text
    .replace(/\|[-:|\s]+\|/g, " ")
    .replace(/\|/g, ", ")
    .replace(/[*_`#>~]+/g, "")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

function pickIndianVoice(): SpeechSynthesisVoice | null {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) return null;
  const voices = window.speechSynthesis.getVoices();
  if (!voices.length) return null;

  const isEnIn = (v: SpeechSynthesisVoice) => v.lang.toLowerCase() === "en-in";
  const isHiIn = (v: SpeechSynthesisVoice) => v.lang.toLowerCase() === "hi-in";
  const isIndiaName = (v: SpeechSynthesisVoice) =>
    /(india|indian|hindi|rishi|veena|lekha|heera|neerja|prabhat|aditi|raveena)/i.test(v.name);

  // 1. Prefer Google/Microsoft/Natural en-IN voices
  const preferredEnIn = voices.find(
    (v) => isEnIn(v) && /(google|natural|neural|microsoft|neerja|prabhat|heera|rishi|veena)/i.test(v.name)
  );
  if (preferredEnIn) return preferredEnIn;

  // 2. Any en-IN voice
  const anyEnIn = voices.find(isEnIn);
  if (anyEnIn) return anyEnIn;

  // 3. Any Indian-named voice
  const byName = voices.find(isIndiaName);
  if (byName) return byName;

  // 4. Hindi (India) voice (reads Hinglish very naturally)
  const hiIn = voices.find(isHiIn);
  if (hiIn) return hiIn;

  return null;
}

export function useVoice() {
  const [supported] = useState(() => getRecognitionCtor() !== null);
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const silenceTimerRef = useRef<number | null>(null);
  const voiceRef = useRef<SpeechSynthesisVoice | null>(null);

  const clearSilenceTimer = useCallback(() => {
    if (silenceTimerRef.current !== null) {
      window.clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
  }, []);

  // Preload voices asynchronously (Chrome populates getVoices() after voiceschanged).
  useEffect(() => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    const loadVoices = () => {
      voiceRef.current = pickIndianVoice();
    };
    loadVoices();
    window.speechSynthesis.addEventListener?.("voiceschanged", loadVoices);
    return () => {
      window.speechSynthesis.removeEventListener?.("voiceschanged", loadVoices);
    };
  }, []);

  const stopListening = useCallback(() => {
    clearSilenceTimer();
    recognitionRef.current?.stop();
    setListening(false);
  }, [clearSilenceTimer]);

  const startListening = useCallback(
    (initialText: string, onUpdate: (fullText: string) => void) => {
      const Ctor = getRecognitionCtor();
      if (!Ctor) return;
      if (listening) {
        stopListening();
        return;
      }

      const prefix = initialText.trim();
      let finalChunk = "";
      const SILENCE_MS = 3000;

      const bumpSilenceTimer = () => {
        clearSilenceTimer();
        silenceTimerRef.current = window.setTimeout(() => {
          recognitionRef.current?.stop();
        }, SILENCE_MS);
      };

      const rec = new Ctor();
      rec.lang = "en-IN";
      rec.continuous = true;
      rec.interimResults = true;
      rec.maxAlternatives = 1;
      rec.onresult = (ev) => {
        bumpSilenceTimer();
        let interim = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const seg = ev.results[i][0]?.transcript ?? "";
          if (ev.results[i].isFinal) {
            finalChunk += (finalChunk ? " " : "") + seg.trim();
          } else {
            interim += seg;
          }
        }
        const spoken = [finalChunk, interim.trim()].filter(Boolean).join(" ");
        const combined = [prefix, spoken].filter(Boolean).join(" ");
        onUpdate(combined);
      };
      rec.onerror = () => {
        clearSilenceTimer();
        setListening(false);
      };
      rec.onend = () => {
        clearSilenceTimer();
        setListening(false);
      };

      recognitionRef.current = rec;
      setListening(true);
      bumpSilenceTimer();
      rec.start();
    },
    [listening, stopListening, clearSilenceTimer]
  );

  const stopSpeaking = useCallback(() => {
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    setSpeaking(false);
  }, []);

  const speak = useCallback(
    (rawText: string) => {
      if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
      const clean = stripMarkdownForSpeech(rawText);
      if (!clean) return;
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(clean);
      const indianVoice = voiceRef.current ?? pickIndianVoice();
      if (indianVoice) {
        utter.voice = indianVoice;
        utter.lang = indianVoice.lang;
      } else {
        utter.lang = "en-IN";
      }
      utter.rate = 1.02;
      utter.onstart = () => setSpeaking(true);
      utter.onend = () => setSpeaking(false);
      utter.onerror = () => setSpeaking(false);
      window.speechSynthesis.speak(utter);
    },
    []
  );

  useEffect(() => {
    return () => {
      clearSilenceTimer();
      recognitionRef.current?.stop();
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
    };
  }, [clearSilenceTimer]);

  return {
    supported,
    listening,
    speaking,
    startListening,
    stopListening,
    speak,
    stopSpeaking,
  };
}
