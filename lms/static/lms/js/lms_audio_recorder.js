/**
 * CSOJ LMS Cross-Browser Speaking Audio Engine (v3 — Single-AudioContext DSP -> Clean PCM WAV)
 *
 * Why v3 fixes BOTH 0-byte recording bugs AND 1st-click silent playback permanently:
 * 1. Uses ONE single persistent AudioContext created on the user's "Bật Micro" click.
 *    Never creates a 2nd AudioContext on the same MediaStream (which fails with 0 bytes on Safari/Chrome)
 *    and never relies on buggy MediaRecorder(MediaStreamAudioDestinationNode) container muxing.
 * 2. Audio DSP chain runs live on that single AudioContext:
 *    MediaStreamSource -> HighPass (95Hz fan/hum cut) -> Presence Peak (3kHz)
 *    -> GainNode (1.0x - 4.0x) -> DynamicsCompressor (anti-clipping)
 *      |-> AnalyserNode (live VU meter)
 *      `-> ScriptProcessorNode (4096) -> silentGain (0.0) -> destination
 * 3. Encodes clean 24kHz/22.05kHz 16-bit Mono RIFF/WAV (exact integer decimation, ~48 KB/s):
 *    - ALWAYS starts at t = 0.000s (zero timestamp offset!)
 *    - ALWAYS has exact duration in the 44-byte RIFF header (never Infinity!)
 *    - 1st-click playback works instantly on macOS Safari, iOS Safari, Chrome, Edge, Firefox
 *    - 100% preserves Gain & Noise Filter DSP settings
 *    - Automatic fallback to direct MediaRecorder(rawStream, timeslice=250ms) only if Web Audio is unavailable.
 */
(function (global) {
    'use strict';

    function detectPlatform() {
        var ua = navigator.userAgent || '';
        var isIOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
        var isSafari = /^((?!chrome|android|crios|fxios).)*safari/i.test(ua);
        return { isIOS: isIOS, isSafari: isSafari };
    }

    function pickBestMimeType() {
        if (!global.MediaRecorder || typeof MediaRecorder.isTypeSupported !== 'function') return '';
        var plat = detectPlatform();
        var candidates = (plat.isSafari || plat.isIOS)
            ? ['audio/mp4', 'audio/mp4;codecs=mp4a.40.2', 'audio/webm;codecs=opus', 'audio/webm']
            : ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4'];
        for (var i = 0; i < candidates.length; i++) {
            try {
                if (MediaRecorder.isTypeSupported(candidates[i])) return candidates[i];
            } catch (e) {}
        }
        return '';
    }

    /**
     * Encode collected Int16Array PCM chunks into a standard 16-bit Mono RIFF/WAVE Blob.
     * Byte-accurate little-endian header ensures instant 1st-click playback & exact duration everywhere.
     */
    function buildWavBlobFromInt16(int16Chunks, sampleRate) {
        var totalSamples = 0;
        for (var i = 0; i < int16Chunks.length; i++) totalSamples += int16Chunks[i].length;
        var dataBytes = totalSamples * 2;
        var buffer = new ArrayBuffer(44 + dataBytes);
        var view = new DataView(buffer);

        function writeStr(offset, str) {
            for (var j = 0; j < str.length; j++) view.setUint8(offset + j, str.charCodeAt(j));
        }

        writeStr(0, 'RIFF');
        view.setUint32(4, 36 + dataBytes, true);
        writeStr(8, 'WAVE');
        writeStr(12, 'fmt ');
        view.setUint32(16, 16, true);            // PCM chunk size
        view.setUint16(20, 1, true);             // PCM format (linear)
        view.setUint16(22, 1, true);             // Mono (1 channel)
        view.setUint32(24, sampleRate, true);    // Sample rate
        view.setUint32(28, sampleRate * 2, true);// Byte rate (sampleRate * 1 * 16/8)
        view.setUint16(32, 2, true);             // Block align
        view.setUint16(34, 16, true);            // Bits per sample
        writeStr(36, 'data');
        view.setUint32(40, dataBytes, true);

        var offset = 44;
        for (var c = 0; c < int16Chunks.length; c++) {
            var ch = int16Chunks[c];
            for (var k = 0; k < ch.length; k++) {
                view.setInt16(offset, ch[k], true);
                offset += 2;
            }
        }
        return new Blob([buffer], { type: 'audio/wav' });
    }

    /**
     * Shared reliable audio player helper:
     * - Pre-fetches server audio into a local Blob URL for instant 1st-click playback & seeking
     * - Automatically repairs Chrome WebM Infinity duration for legacy recordings
     */
    function prepareAudioElementForPlayback(audioEl, url, knownDurationSec, onReady) {
        if (!audioEl || !url) return;
        audioEl.pause();
        try { audioEl.currentTime = 0; } catch (e) {}

        function finalize(srcUrl) {
            audioEl.preload = 'auto';
            audioEl.src = srcUrl;
            audioEl.load();

            var settled = false;
            function done() {
                if (settled) return;
                settled = true;
                var dur = (isFinite(audioEl.duration) && audioEl.duration > 0) ? audioEl.duration : (knownDurationSec || 0);
                if (typeof onReady === 'function') onReady(dur);
            }

            audioEl.addEventListener('loadedmetadata', function onMeta() {
                audioEl.removeEventListener('loadedmetadata', onMeta);
                if (audioEl.duration === Infinity || isNaN(audioEl.duration)) {
                    var onSeekBack = function () {
                        audioEl.removeEventListener('timeupdate', onSeekBack);
                        try { audioEl.currentTime = 0; } catch (e) {}
                        done();
                    };
                    audioEl.addEventListener('timeupdate', onSeekBack);
                    try { audioEl.currentTime = 1e7; } catch (e) { done(); }
                    setTimeout(done, 450);
                } else {
                    done();
                }
            });
            setTimeout(done, 700);
        }

        if (url.indexOf('blob:') !== 0 && typeof fetch === 'function') {
            fetch(url, { credentials: 'same-origin' })
                .then(function (r) {
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    return r.blob();
                })
                .then(function (blob) {
                    if (audioEl._csojBlobUrl) {
                        try { URL.revokeObjectURL(audioEl._csojBlobUrl); } catch (e) {}
                    }
                    audioEl._csojBlobUrl = URL.createObjectURL(blob);
                    finalize(audioEl._csojBlobUrl);
                })
                .catch(function () {
                    finalize(url);
                });
        } else {
            finalize(url);
        }
    }

    function CsojAudioEngine() {
        this.rawStream = null;

        // Single persistent Web Audio graph (kept on `this` to prevent GC stopping ScriptProcessorNode!)
        this.ctx = null;
        this.source = null;
        this.highPass = null;
        this.clarity = null;
        this.gainNode = null;
        this.compressor = null;
        this.analyser = null;
        this.captureNode = null;
        this.silentGain = null;

        this.gainValue = 1.5;
        this.noiseFilterOn = true;
        this.selectedDeviceId = '';

        // Recording state
        this._pcmAlive = false;
        this._capturing = false;
        this._recMode = '';         // 'wav' | 'mediarecorder'
        this._pcmInt16Chunks = [];
        this._decimStep = 2;
        this._outSampleRate = 24000;
        this._onStoppedCb = null;

        // Fallback MediaRecorder state (only used if Web Audio API is completely unavailable)
        this._recorder = null;
        this._mrChunks = [];

        this._recStartMs = 0;
        this._vuRaf = null;
        this._vuBarEl = null;
        this._vuClipEl = null;
    }

    CsojAudioEngine.prototype.checkEnvironment = function () {
        var reasons = [];
        if (!global.isSecureContext && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
            reasons.push('Trang web đang chạy qua HTTP không bảo mật. Trình duyệt chỉ cho phép ghi âm qua HTTPS (https://...).');
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            reasons.push('Trình duyệt hiện tại không hỗ trợ API ghi âm (getUserMedia). Hãy dùng Chrome, Edge, Firefox hoặc Safari mới nhất.');
        }
        return {
            ok: reasons.length === 0,
            reasons: reasons,
            platform: detectPlatform(),
            hasMediaRecorder: !!global.MediaRecorder,
            bestMime: 'audio/wav'
        };
    };

    CsojAudioEngine.prototype.listMicrophones = function () {
        if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
            return Promise.resolve([]);
        }
        return navigator.mediaDevices.enumerateDevices().then(function (devs) {
            return devs.filter(function (d) { return d.kind === 'audioinput'; });
        }).catch(function () { return []; });
    };

    CsojAudioEngine.prototype._teardownAudioGraph = function () {
        this._pcmAlive = false;
        this._capturing = false;
        try { if (this.captureNode) { this.captureNode.onaudioprocess = null; this.captureNode.disconnect(); } } catch (e) {}
        try { if (this.silentGain) this.silentGain.disconnect(); } catch (e) {}
        try { if (this.analyser) this.analyser.disconnect(); } catch (e) {}
        try { if (this.compressor) this.compressor.disconnect(); } catch (e) {}
        try { if (this.gainNode) this.gainNode.disconnect(); } catch (e) {}
        try { if (this.clarity) this.clarity.disconnect(); } catch (e) {}
        try { if (this.highPass) this.highPass.disconnect(); } catch (e) {}
        try { if (this.source) this.source.disconnect(); } catch (e) {}
        try { if (this.ctx && this.ctx.state !== 'closed') this.ctx.close().catch(function () {}); } catch (e) {}

        this.ctx = null;
        this.source = null;
        this.highPass = null;
        this.clarity = null;
        this.gainNode = null;
        this.compressor = null;
        this.analyser = null;
        this.captureNode = null;
        this.silentGain = null;
    };

    CsojAudioEngine.prototype._setupAudioGraph = function (stream, unlockedCtx) {
        var existingCtx = unlockedCtx || null;
        this._teardownAudioGraph();
        var AudioCtx = global.AudioContext || global.webkitAudioContext;
        if (!AudioCtx || !stream) return Promise.resolve(false);

        try {
            var ctx = (existingCtx && existingCtx.state !== 'closed') ? existingCtx : new AudioCtx();
            this.ctx = ctx;

            var inRate = ctx.sampleRate || 48000;
            if (inRate > 72000) this._decimStep = 4;
            else if (inRate > 32000) this._decimStep = 2;
            else this._decimStep = 1;
            this._outSampleRate = Math.round(inRate / this._decimStep);

            this.source = ctx.createMediaStreamSource(stream);

            this.highPass = ctx.createBiquadFilter();
            this.highPass.type = 'highpass';
            this.highPass.frequency.value = this.noiseFilterOn ? 95 : 20;
            this.highPass.Q.value = 0.707;

            this.clarity = ctx.createBiquadFilter();
            this.clarity.type = 'peaking';
            this.clarity.frequency.value = 3000;
            this.clarity.Q.value = 1.0;
            this.clarity.gain.value = this.noiseFilterOn ? 2.5 : 0;

            this.gainNode = ctx.createGain();
            this.gainNode.gain.value = Math.max(0.5, Math.min(4.0, this.gainValue));

            this.compressor = ctx.createDynamicsCompressor();
            this.compressor.threshold.value = -16;
            this.compressor.knee.value = 18;
            this.compressor.ratio.value = 4;
            this.compressor.attack.value = 0.005;
            this.compressor.release.value = 0.12;

            this.analyser = ctx.createAnalyser();
            this.analyser.fftSize = 256;

            this.source.connect(this.highPass);
            this.highPass.connect(this.clarity);
            this.clarity.connect(this.gainNode);
            this.gainNode.connect(this.compressor);
            this.compressor.connect(this.analyser);

            // Tap PCM directly after DSP Compressor -> silentGain -> destination (zero speaker echo, never culled!)
            if (typeof ctx.createScriptProcessor === 'function') {
                var self = this;
                this.captureNode = ctx.createScriptProcessor(4096, 1, 1);
                this.silentGain = ctx.createGain();
                this.silentGain.gain.value = 0.00001;

                this.captureNode.onaudioprocess = function (ev) {
                    self._pcmAlive = true;
                    // Guarantee zero audio feedback on output
                    if (ev.outputBuffer && ev.outputBuffer.numberOfChannels > 0) {
                        var outBuf = ev.outputBuffer.getChannelData(0);
                        for (var z = 0; z < outBuf.length; z++) outBuf[z] = 0;
                    }
                    if (!self._capturing) return;

                    var input = ev.inputBuffer.getChannelData(0);
                    var step = self._decimStep;
                    var outLen = Math.floor(input.length / step);
                    if (outLen <= 0) return;

                    var pcm16 = new Int16Array(outLen);
                    for (var i = 0; i < outLen; i++) {
                        var sum = 0;
                        var base = i * step;
                        for (var k = 0; k < step; k++) sum += input[base + k];
                        var s = sum / step;
                        if (s > 1) s = 1;
                        else if (s < -1) s = -1;
                        pcm16[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF);
                    }
                    self._pcmInt16Chunks.push(pcm16);
                };

                this.compressor.connect(this.captureNode);
                this.captureNode.connect(this.silentGain);
                this.silentGain.connect(ctx.destination);
            }

            if (ctx.state === 'suspended') {
                return ctx.resume().then(function () { return true; }).catch(function () { return true; });
            }
            return Promise.resolve(true);
        } catch (err) {
            this._teardownAudioGraph();
            return Promise.resolve(false);
        }
    };

    CsojAudioEngine.prototype.initMic = function (opts) {
        opts = opts || {};
        if (typeof opts.deviceId === 'string') this.selectedDeviceId = opts.deviceId;
        if (typeof opts.noiseFilterOn === 'boolean') this.noiseFilterOn = opts.noiseFilterOn;
        if (typeof opts.gainValue === 'number') this.gainValue = opts.gainValue;

        this.releaseMicOnly();

        // CRITICAL SAFARI FIX: Create & unlock AudioContext SYNCHRONOUSLY inside user click gesture
        // BEFORE awaiting getUserMedia() (otherwise Safari expires the gesture and suspends AudioContext!).
        var AudioCtx = global.AudioContext || global.webkitAudioContext;
        var unlockedCtx = null;
        if (AudioCtx) {
            try {
                unlockedCtx = new AudioCtx();
                if (unlockedCtx.state === 'suspended') {
                    unlockedCtx.resume().catch(function () {});
                }
            } catch (e) {
                unlockedCtx = null;
            }
        }

        var audioConstraints = {
            echoCancellation: { ideal: this.noiseFilterOn },
            noiseSuppression: { ideal: this.noiseFilterOn },
            autoGainControl: { ideal: this.noiseFilterOn },
            channelCount: { ideal: 1 }
        };
        if (this.selectedDeviceId) {
            audioConstraints.deviceId = { ideal: this.selectedDeviceId };
        }

        var self = this;
        return navigator.mediaDevices.getUserMedia({ audio: audioConstraints }).catch(function () {
            return navigator.mediaDevices.getUserMedia({ audio: true });
        }).then(function (stream) {
            self.rawStream = stream;
            return self._setupAudioGraph(stream, unlockedCtx).then(function () {
                return {
                    stream: stream,
                    trackLabel: (stream.getAudioTracks()[0] && stream.getAudioTracks()[0].label) || 'Micro mặc định'
                };
            });
        }).catch(function (err) {
            if (unlockedCtx && unlockedCtx.state !== 'closed') {
                try { unlockedCtx.close().catch(function () {}); } catch (e) {}
            }
            throw err;
        });
    };

    CsojAudioEngine.prototype.setGain = function (val) {
        this.gainValue = Math.max(0.5, Math.min(4.0, parseFloat(val) || 1.0));
        if (this.gainNode && this.ctx) {
            this.gainNode.gain.setTargetAtTime(this.gainValue, this.ctx.currentTime, 0.02);
        }
    };

    CsojAudioEngine.prototype.setNoiseFilter = function (enabled) {
        this.noiseFilterOn = !!enabled;
        if (this.highPass && this.ctx) {
            this.highPass.frequency.setTargetAtTime(this.noiseFilterOn ? 95 : 20, this.ctx.currentTime, 0.02);
        }
        if (this.clarity && this.ctx) {
            this.clarity.gain.setTargetAtTime(this.noiseFilterOn ? 2.5 : 0, this.ctx.currentTime, 0.02);
        }
        if (this.rawStream) {
            var track = this.rawStream.getAudioTracks()[0];
            if (track && typeof track.applyConstraints === 'function') {
                track.applyConstraints({
                    echoCancellation: this.noiseFilterOn,
                    noiseSuppression: this.noiseFilterOn,
                    autoGainControl: this.noiseFilterOn
                }).catch(function () {});
            }
        }
    };

    CsojAudioEngine.prototype.resumeAudioContext = function () {
        if (this.ctx && this.ctx.state === 'suspended') {
            return this.ctx.resume().catch(function () {});
        }
        return Promise.resolve();
    };

    CsojAudioEngine.prototype.startVuMeter = function (barElement, clipElement, pctElement) {
        this.stopVuMeter();
        this._vuBarEl = barElement;
        this._vuClipEl = clipElement;
        this._vuPctEl = pctElement || null;
        if (!this.analyser || !barElement) return;

        var analyser = this.analyser;
        var data = new Uint8Array(analyser.frequencyBinCount);
        var self = this;

        function tick() {
            if (!self.analyser) return;
            analyser.getByteTimeDomainData(data);
            var sum = 0, peak = 0;
            for (var i = 0; i < data.length; i++) {
                var v = Math.abs((data[i] - 128) / 128);
                sum += v * v;
                if (v > peak) peak = v;
            }
            var rms = Math.sqrt(sum / data.length);
            var pct = Math.min(100, Math.round(rms * 310));
            barElement.style.width = pct + '%';
            if (pctElement) pctElement.textContent = pct + '%';
            if (clipElement) clipElement.style.display = peak > 0.94 ? 'inline' : 'none';
            self._vuRaf = requestAnimationFrame(tick);
        }
        tick();
    };

    CsojAudioEngine.prototype.stopVuMeter = function () {
        if (this._vuRaf) {
            cancelAnimationFrame(this._vuRaf);
            this._vuRaf = null;
        }
    };

    CsojAudioEngine.prototype.isRecording = function () {
        if (this._recMode === 'wav') return this._capturing;
        if (this._recMode === 'mediarecorder') return !!(this._recorder && this._recorder.state === 'recording');
        return false;
    };

    CsojAudioEngine.prototype.startRecording = function (onStopped) {
        if (!this.rawStream) throw new Error('Micro chưa được kích hoạt.');
        if (this.isRecording()) this.stopRecording();

        this._recStartMs = Date.now();
        this._onStoppedCb = onStopped;
        this._pcmInt16Chunks = [];
        this._mrChunks = [];

        // Ensure AudioContext is awake
        if (this.ctx && this.ctx.state === 'suspended') {
            this.ctx.resume().catch(function () {});
        }

        // Primary Mode: Direct Single-AudioContext DSP -> 16-bit Mono WAV (100% Safari/Chrome reliable, t=0.000s!)
        if (this.ctx && this.captureNode && (this._pcmAlive || this.ctx.state === 'running')) {
            this._recMode = 'wav';
            this._capturing = true;
            return;
        }

        // Fallback Mode: Direct MediaRecorder on rawStream (never on a 2nd AudioContext destination!)
        if (global.MediaRecorder) {
            var self = this;
            var mime = pickBestMimeType();
            this._recMode = 'mediarecorder';
            var opts = {};
            if (mime) opts.mimeType = mime;
            try {
                this._recorder = mime ? new MediaRecorder(this.rawStream, opts) : new MediaRecorder(this.rawStream);
            } catch (e) {
                this._recorder = new MediaRecorder(this.rawStream);
            }
            this._recorder.ondataavailable = function (ev) {
                if (ev.data && ev.data.size > 0) self._mrChunks.push(ev.data);
            };
            this._recorder.onstop = function () {
                var dur = Math.max(1, Math.round((Date.now() - self._recStartMs) / 1000));
                var finalMime = (self._recorder && self._recorder.mimeType) || mime || 'audio/webm';
                var blob = new Blob(self._mrChunks, { type: finalMime });
                self._mrChunks = [];
                self._recMode = '';
                if (typeof self._onStoppedCb === 'function') {
                    var cb = self._onStoppedCb;
                    self._onStoppedCb = null;
                    cb({ blob: blob, durationSec: dur, mimeType: finalMime });
                }
            };
            this._recorder.start(250);
            return;
        }

        throw new Error('Trình duyệt không hỗ trợ ghi âm.');
    };

    CsojAudioEngine.prototype.stopRecording = function () {
        if (this._recMode === 'wav' && this._capturing) {
            this._capturing = false;
            this._recMode = '';
            var chunks = this._pcmInt16Chunks;
            this._pcmInt16Chunks = [];
            var blob = buildWavBlobFromInt16(chunks, this._outSampleRate);
            var totalSamples = 0;
            for (var i = 0; i < chunks.length; i++) totalSamples += chunks[i].length;
            var dur = totalSamples > 0
                ? Math.max(1, Math.round(totalSamples / this._outSampleRate))
                : Math.max(1, Math.round((Date.now() - this._recStartMs) / 1000));
            if (typeof this._onStoppedCb === 'function') {
                var cb = this._onStoppedCb;
                this._onStoppedCb = null;
                cb({ blob: blob, durationSec: dur, mimeType: 'audio/wav' });
            }
            return;
        }
        if (this._recMode === 'mediarecorder' && this._recorder && this._recorder.state === 'recording') {
            try { this._recorder.requestData(); } catch (e) {}
            this._recorder.stop();
        }
    };

    CsojAudioEngine.prototype.releaseMicOnly = function () {
        this.stopVuMeter();
        this._teardownAudioGraph();
        if (this.rawStream) {
            this.rawStream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
            this.rawStream = null;
        }
    };

    CsojAudioEngine.prototype.destroy = function () {
        if (this.isRecording()) {
            try { this.stopRecording(); } catch (e) {}
        }
        this.releaseMicOnly();
    };

    global.CsojAudioEngine = CsojAudioEngine;
    global.csojPrepareAudioPlayback = prepareAudioElementForPlayback;
})(window);
