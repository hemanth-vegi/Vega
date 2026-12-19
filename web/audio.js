class VegaAudioManager {
  constructor() {
    this.sharedStream = null;
    this.consumers = new Set();
    this._unlockHandler = null;
    this.currentTurnId = null;
    this.lastSpokenText = "";
    this.lastSpokenTs = 0;
    this.currentAudio = null;
    this.speechEpoch = 0;
    this.bindGlobalUnlock();
    this.bindTeardown();
  }

  cancelAudio() {
    if (this.currentAudio) {
      try {
        this.currentAudio.pause();
        this.currentAudio.currentTime = 0;
      } catch (e) {}
      this.currentAudio = null;
    }
    if (window.__vegaAudioPlayer) {
      try {
        window.__vegaAudioPlayer.pause();
        window.__vegaAudioPlayer.currentTime = 0;
      } catch (e) {}
      window.__vegaAudioPlayer = null;
    }
    if (typeof window !== 'undefined' && window.speechSynthesis) {
      try {
        window.speechSynthesis.cancel();
      } catch (e) {}
    }
  }

  invalidateSpeech() {
    this.speechEpoch += 1;
    this.cancelAudio();
    return this.speechEpoch;
  }

  beginSpeechRequest() {
    this.invalidateSpeech();
    return this.speechEpoch;
  }

  isSpeechCurrent(epoch) {
    return epoch === this.speechEpoch;
  }

  stopAllSpeech(cancelGeneration = false) {
    this.invalidateSpeech();
    const fetchFunc = window.apiFetch || window.fetch;
    const endpoint = cancelGeneration ? '/api/stop' : '/api/voice/stop';
    return fetchFunc(endpoint, { method: 'POST' }).catch(() => null);
  }

  shouldPlaySpeech(text, turnId = null) {
    const clean = (text || '').trim();
    if (!clean) return false;
    const now = Date.now();
    if (turnId && this.currentTurnId === turnId && (now - this.lastSpokenTs < 15000)) {
      return false;
    }
    if (clean === this.lastSpokenText && (now - this.lastSpokenTs < 3500)) {
      return false;
    }
    this.currentTurnId = turnId || ('turn_' + now + '_' + Math.random().toString(36).slice(2, 7));
    this.lastSpokenText = clean;
    this.lastSpokenTs = now;
    return true;
  }

  getContext() {
    if (window.audioCtx && window.audioCtx.state === 'closed') {
      window.audioCtx = null;
    }
    return window.audioCtx || null;
  }

  async ensureRunningContext() {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      throw new Error('Web Audio API is not supported in this browser.');
    }
    if (!window.audioCtx || window.audioCtx.state === 'closed') {
      window.audioCtx = new AudioCtx();
    }
    if (window.audioCtx.state === 'suspended') {
      try {
        await window.audioCtx.resume();
        console.log('[QA System] AudioContext globally resumed.');
      } catch (err) {
        console.error('AudioContext resume failed:', err);
        throw err;
      }
    }
    if (window.audioCtx.state !== 'running') {
      throw new Error(`AudioContext is not running: ${window.audioCtx.state}`);
    }
    return window.audioCtx;
  }

  bindGlobalUnlock() {
    if (window.__vegaAudioUnlockBound) return;
    window.__vegaAudioUnlockBound = true;
    const target = document.body || document;
    const unlockAudio = async () => {
      try {
        if (!window.audioCtx) return;
        if (window.audioCtx.state === 'closed') {
          window.audioCtx = null;
          return;
        }
        if (window.audioCtx.state === 'suspended') {
          await window.audioCtx.resume();
          console.log('[QA System] AudioContext globally resumed.');
        }
        if (window.audioCtx.state === 'running' && typeof target.removeEventListener === 'function') {
          target.removeEventListener('click', unlockAudio);
          target.removeEventListener('touchstart', unlockAudio);
          target.removeEventListener('keydown', unlockAudio);
        }
      } catch (err) {
        console.warn('AudioContext interaction resume warning:', err);
      }
    };
    this._unlockHandler = unlockAudio;
    target.addEventListener('click', unlockAudio);
    target.addEventListener('touchstart', unlockAudio, { passive: true });
    target.addEventListener('keydown', unlockAudio);
  }

  async acquireStream(consumerId) {
    if (!consumerId) throw new Error('consumerId is required to acquire microphone stream.');
    if (this.sharedStream && this.sharedStream.active) {
      this.consumers.add(consumerId);
      return this.sharedStream;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('navigator.mediaDevices.getUserMedia is unavailable in this browser context.');
    }
    try {
      const constraints = {
        audio: {
          channelCount: { ideal: 1 },
          sampleRate: { ideal: 16000 },
          echoCancellation: { ideal: false },
          noiseSuppression: { ideal: false },
          autoGainControl: { ideal: false }
        },
        video: false
      };
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia(constraints);
      } catch (constraintErr) {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      }
      this.sharedStream = stream;
      this.consumers.add(consumerId);
      return stream;
    } catch (micErr) {
      if (micErr.name === 'NotAllowedError' || micErr.name === 'PermissionDeniedError') {
        console.error('DOMException NotAllowedError: Microphone access was denied by user or permission policy.', micErr);
      } else if (micErr.name === 'SecurityError') {
        console.error('DOMException SecurityError: Microphone access requires HTTPS or localhost.', micErr);
      } else if (micErr.name === 'NotFoundError' || micErr.name === 'DevicesNotFoundError') {
        console.error('DOMException NotFoundError: No microphone input hardware found.', micErr);
      } else if (micErr.name === 'NotReadableError' || micErr.name === 'TrackStartError') {
        console.error('DOMException NotReadableError: Microphone is busy or locked by another application.', micErr);
      } else {
        console.error(`Microphone initialization DOMException (${micErr.name || 'Error'}):`, micErr.message || micErr);
      }
      throw micErr;
    }
  }

  releaseStream(consumerId) {
    if (consumerId) this.consumers.delete(consumerId);
    if (this.consumers.size === 0 && this.sharedStream) {
      try {
        this.sharedStream.getTracks().forEach(track => track.stop());
      } catch (e) {
        console.warn('Error stopping shared microphone tracks:', e);
      }
      this.sharedStream = null;
    }
  }

  static sanitizeForSpeech(text) {
    if (!text || typeof text !== 'string') return '';
    let t = text
      .replace(/```[\s\S]*?```/g, ' ')
      .replace(/```[\s\S]*$/g, ' ')
      .replace(/\[([^\]]+)\]\(https?:\/\/[^)\s]+\)/g, '$1')
      .replace(/https?:\/\/\S+/g, ' ')
      .replace(/<[^>]+>/g, ' ')
      .replace(/(?:^|\n)\s*[*_#`\s]*(?:\[(?:Interview\s+Phrasing\s+Tip|English\s+Tip)\]|(?:Interview\s+(?:phrasing\s+)?tip|English\s+tip)\s*:)[\s\S]*$/i, '');
    const kept = [];
    for (const rawLine of t.split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line) continue;
      if (/^(?:[-*_=]\s*){3,}$/.test(line)) continue;
      if (/^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*\|?)?$/.test(line)) continue;
      if (line.startsWith('|') && line.endsWith('|')) continue;
      kept.push(line.replace(/^\s*(?:[-•*]|\d+\.)\s+/, ''));
    }
    return kept.join(' ')
      .replace(/`([^`]*)`/g, '$1')
      .replace(/(?:-{2,}|={2,}|\*{2,}|_{2,})/g, ' ')
      .replace(/[*_~#|>•]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  sanitizeForSpeech(text) {
    return VegaAudioManager.sanitizeForSpeech(text);
  }

  teardown() {
    this.consumers.clear();
    if (this._unlockHandler) {
      const target = document.body || document;
      if (typeof target.removeEventListener === 'function') {
        target.removeEventListener('click', this._unlockHandler);
        target.removeEventListener('touchstart', this._unlockHandler);
        target.removeEventListener('keydown', this._unlockHandler);
      }
    }
    if (this.sharedStream) {
      try {
        this.sharedStream.getTracks().forEach(track => track.stop());
      } catch (e) {}
      this.sharedStream = null;
    }
    if (window.audioCtx && window.audioCtx.state !== 'closed') {
      try {
        window.audioCtx.close();
      } catch (e) {}
      window.audioCtx = null;
    }
  }

  bindTeardown() {
    if (window.__vegaAudioTeardownBound) return;
    window.__vegaAudioTeardownBound = true;
    window.addEventListener('beforeunload', () => this.teardown());
  }
}

window.VegaAudioManager = window.VegaAudioManager || new VegaAudioManager();
