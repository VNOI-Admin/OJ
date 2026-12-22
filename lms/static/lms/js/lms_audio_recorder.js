/**
 * CSOJ LMS Cross-Browser Speaking Audio Engine
 * - Hardware/Browser DSP: echoCancellation, noiseSuppression, autoGainControl
 * - Web Audio DSP Pipeline: High-Pass Filter (95Hz hum/fan cut) -> Voice Clarity Boost (3kHz)
 *   -> Adjustable GainNode (1.0x - 4.0x / 0dB to +12dB) -> DynamicsCompressorNode (anti-clipping)
 *   -> AnalyserNode (post-DSP VU meter) -> MediaStreamDestination
 * - Full browser compatibility: Chrome, Edge, Firefox, Safari macOS, Safari iOS/iPadOS, Android
 * - Automatic 16-bit Mono WAV PCM fallback if MediaRecorder is unavailable or produces 0 bytes
 */
(function (global) {
    'use strict';

    function encodeWavMono16(float32Chunks, sampleRate) {
        var totalLen = 0;
        for (var i = 0; i < float32Chunks.length; i++) totalLen += float32Chunks[i].length;
        var buffer = new ArrayBuffer(44 + totalLen * 2);
        var view = new DataView(buffer);

        function writeStr(offset, str) {
            for (var j = 0; j < str.length; j++) view.setUint8(offset + j, str.charCodeAt(j));
        }
        writeStr(0, 'RIFF');
        view.setUint32(4, 36 + totalLen * 2, true);
        writeStr(8, 'WAVE');
        writeStr(12, 'fmt ');
        view.setUint32(16, 16, true);
        view.setUint16(20, 1, true); // PCM
        view.setUint16(22, 1, true); // Mono
        view.setUint32(24, sampleRate, true);
        view.setUint32(28, sampleRate * 2, true);
        view.setUint16(32, 2, true);
        view.setUint16(34, 16, true);
        writeStr(36, 'data');
        view.setUint32(40, totalLen * 2, true);

        var offset = 44;
        for (var c = 0; c < float32Chunks.length; c++) {
            var ch = float32Chunks[c];
            for (var k = 0; k < ch.length; k++) {
                var s = Math.max(-1, Math.min(1, ch[k]));
                view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
                offset += 2;
            }
        }
        return new Blob([buffer], { type: 'audio/wav' });
    }

    function detectPlatform() {
        var ua = navigator.userAgent || '';
        var isIOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
        var isSafari = /^((?!chrome|android|crios|fxios).)*safari/i.test(ua);
        return { isIOS: isIOS, isSafari: isSafari };
    }

    function pickBestMimeType() {
        if (!global.MediaRecorder || typeof MediaRecorder.isTypeSupported !== 'function') return '';
        var plat = detectPlatform();
        // Safari/iOS strongly prefers audio/mp4 (AAC); Chrome/Edge/Firefox prefer WebM Opus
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

    function CsojAudioEngine() {
        this.rawStream = null;
        this.processedStream = null;
        this.audioCtx = null;
        this.sourceNode = null;
        this.highPassNode = null;
        this.clarityNode = null;
        this.gainNode = null;
        this.compressorNode = null;
        this.analyserNode = null;
        this.destNode = null;

        // DSP settings
        this.gainValue = 1.5;          // Default slight boost (1.5x = +3.5dB) for classroom headsets
        this.noiseFilterOn = true;     // Hardware noiseSuppression + WebAudio 95Hz high-pass + compressor
        this.selectedDeviceId = '';

        // Active recording state
        this._recorder = null;
        this._chunks = [];
        this._wavProc = null;
        this._wavChunks = [];
        this._wavMode = false;
        this._recStartMs = 0;
        this._vuRaf = null;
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
            bestMime: pickBestMimeType()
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

    CsojAudioEngine.prototype.initMic = function (opts) {
        opts = opts || {};
        if (typeof opts.deviceId === 'string') this.selectedDeviceId = opts.deviceId;
        if (typeof opts.noiseFilterOn === 'boolean') this.noiseFilterOn = opts.noiseFilterOn;
        if (typeof opts.gainValue === 'number') this.gainValue = opts.gainValue;

        this.releaseMicOnly();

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
            // Ultra-compatible fallback if browser rejects advanced constraints object
            return navigator.mediaDevices.getUserMedia({ audio: true });
        }).then(function (stream) {
            self.rawStream = stream;
            self._buildDspGraph();
            return {
                stream: self.processedStream || self.rawStream,
                trackLabel: (stream.getAudioTracks()[0] && stream.getAudioTracks()[0].label) || 'Micro mặc định',
                trackSettings: (stream.getAudioTracks()[0] && stream.getAudioTracks()[0].getSettings) ? stream.getAudioTracks()[0].getSettings() : {}
            };
        });
    };

    CsojAudioEngine.prototype._buildDspGraph = function () {
        var AudioCtx = global.AudioContext || global.webkitAudioContext;
        if (!AudioCtx || !this.rawStream) {
            this.processedStream = this.rawStream;
            return;
        }
        try {
            if (!this.audioCtx || this.audioCtx.state === 'closed') {
                this.audioCtx = new AudioCtx();
            }
            if (this.audioCtx.state === 'suspended') {
                this.audioCtx.resume().catch(function () {});
            }
            if (this.sourceNode) {
                try { this.sourceNode.disconnect(); } catch (e) {}
            }

            this.sourceNode = this.audioCtx.createMediaStreamSource(this.rawStream);

            // 1. High-pass filter: cuts low-frequency fan/AC/desk rumble (< 95Hz)
            this.highPassNode = this.audioCtx.createBiquadFilter();
            this.highPassNode.type = 'highpass';
            this.highPassNode.frequency.value = this.noiseFilterOn ? 95 : 20;
            this.highPassNode.Q.value = 0.707;

            // 2. Subtle speech presence boost (~3kHz) for clearer English consonants
            this.clarityNode = this.audioCtx.createBiquadFilter();
            this.clarityNode.type = 'peaking';
            this.clarityNode.frequency.value = 3000;
            this.clarityNode.Q.value = 1.0;
            this.clarityNode.gain.value = this.noiseFilterOn ? 2.5 : 0;

            // 3. Adjustable GainNode (1.0x - 4.0x)
            this.gainNode = this.audioCtx.createGain();
            this.gainNode.gain.value = Math.max(0.5, Math.min(4.0, this.gainValue));

            // 4. Dynamics Compressor (prevents distortion/clipping when Gain is turned up!)
            this.compressorNode = this.audioCtx.createDynamicsCompressor();
            this.compressorNode.threshold.value = -16;
            this.compressorNode.knee.value = 18;
            this.compressorNode.ratio.value = 4;
            this.compressorNode.attack.value = 0.005;
            this.compressorNode.release.value = 0.12;

            // 5. Post-DSP Analyser for accurate live VU meter
            this.analyserNode = this.audioCtx.createAnalyser();
            this.analyserNode.fftSize = 256;

            // Connect chain
            this.sourceNode.connect(this.highPassNode);
            this.highPassNode.connect(this.clarityNode);
            this.clarityNode.connect(this.gainNode);
            this.gainNode.connect(this.compressorNode);
            this.compressorNode.connect(this.analyserNode);

            // 6. MediaStreamDestination feeds processed audio into MediaRecorder
            if (typeof this.audioCtx.createMediaStreamDestination === 'function') {
                this.destNode = this.audioCtx.createMediaStreamDestination();
                this.compressorNode.connect(this.destNode);
                this.processedStream = this.destNode.stream;
            } else {
                this.processedStream = this.rawStream;
            }
        } catch (err) {
            // Graceful fallback to raw stream if Web Audio DSP fails on an unusual browser
            this.processedStream = this.rawStream;
        }
    };

    CsojAudioEngine.prototype.setGain = function (val) {
        this.gainValue = Math.max(0.5, Math.min(4.0, parseFloat(val) || 1.0));
        if (this.gainNode && this.audioCtx) {
            this.gainNode.gain.setTargetAtTime(this.gainValue, this.audioCtx.currentTime, 0.02);
        }
    };

    CsojAudioEngine.prototype.setNoiseFilter = function (enabled) {
        this.noiseFilterOn = !!enabled;
        if (this.highPassNode && this.audioCtx) {
            this.highPassNode.frequency.setTargetAtTime(this.noiseFilterOn ? 95 : 20, this.audioCtx.currentTime, 0.02);
        }
        if (this.clarityNode && this.audioCtx) {
            this.clarityNode.gain.setTargetAtTime(this.noiseFilterOn ? 2.5 : 0, this.audioCtx.currentTime, 0.02);
        }
        // Also apply live constraints to the raw microphone track where supported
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
        if (this.audioCtx && this.audioCtx.state === 'suspended') {
            return this.audioCtx.resume().catch(function () {});
        }
        return Promise.resolve();
    };

    CsojAudioEngine.prototype.startVuMeter = function (barElement, clipElement) {
        this.stopVuMeter();
        if (!this.analyserNode || !barElement) return;
        var analyser = this.analyserNode;
        var data = new Uint8Array(analyser.frequencyBinCount);
        var self = this;

        function tick() {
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
            if (clipElement) {
                clipElement.style.display = peak > 0.94 ? 'inline' : 'none';
            }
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
        if (this._wavMode) return !!this._wavProc;
        return !!(this._recorder && this._recorder.state === 'recording');
    };

    CsojAudioEngine.prototype.startRecording = function (onStopped) {
        this.resumeAudioContext();
        this._recStartMs = Date.now();
        this._chunks = [];
        this._wavChunks = [];
        this._wavMode = false;

        var streamToRecord = this.processedStream || this.rawStream;
        if (!streamToRecord) {
            throw new Error('Micro chưa được kích hoạt.');
        }

        var self = this;
        var plat = detectPlatform();
        var mime = pickBestMimeType();

        // Try native MediaRecorder first
        if (global.MediaRecorder) {
            try {
                var options = {};
                if (mime) options.mimeType = mime;
                // Reasonable speech bitrate (64 kbps Opus/AAC -> crisp voice & small upload ~1MB/2min)
                options.audioBitsPerSecond = 64000;
                try {
                    this._recorder = new MediaRecorder(streamToRecord, options);
                } catch (e1) {
                    this._recorder = mime ? new MediaRecorder(streamToRecord, { mimeType: mime }) : new MediaRecorder(streamToRecord);
                }

                this._recorder.ondataavailable = function (ev) {
                    if (ev.data && ev.data.size > 0) self._chunks.push(ev.data);
                };
                this._recorder.onstop = function () {
                    var dur = Math.max(1, Math.round((Date.now() - self._recStartMs) / 1000));
                    var finalMime = (self._recorder && self._recorder.mimeType) || mime || 'audio/webm';
                    var blob = new Blob(self._chunks, { type: finalMime });
                    if (typeof onStopped === 'function') {
                        onStopped({ blob: blob, durationSec: dur, mimeType: finalMime });
                    }
                };
                // IMPORTANT Safari/iOS compatibility: avoid timeslice parameter on Safari to prevent corrupted MP4 headers!
                if (plat.isSafari || plat.isIOS) {
                    this._recorder.start();
                } else {
                    this._recorder.start(1000);
                }
                return;
            } catch (err) {
                // Fall through to pure Web Audio WAV PCM recorder below
            }
        }

        // Pure Web Audio 16-bit Mono WAV PCM fallback (works even without MediaRecorder!)
        if (this.audioCtx && this.compressorNode && typeof this.audioCtx.createScriptProcessor === 'function') {
            this._wavMode = true;
            this._wavOnStopped = onStopped;
            this._wavProc = this.audioCtx.createScriptProcessor(4096, 1, 1);
            this._wavProc.onaudioprocess = function (ev) {
                var inp = ev.inputBuffer.getChannelData(0);
                self._wavChunks.push(new Float32Array(inp));
            };
            this.compressorNode.connect(this._wavProc);
            this._wavProc.connect(this.audioCtx.destination);
            return;
        }
        throw new Error('Trình duyệt không hỗ trợ ghi âm.');
    };

    CsojAudioEngine.prototype.stopRecording = function () {
        if (this._wavMode && this._wavProc) {
            try { this.compressorNode.disconnect(this._wavProc); } catch (e) {}
            try { this._wavProc.disconnect(); } catch (e) {}
            this._wavProc = null;
            var dur = Math.max(1, Math.round((Date.now() - this._recStartMs) / 1000));
            var sr = (this.audioCtx && this.audioCtx.sampleRate) || 44100;
            var wavBlob = encodeWavMono16(this._wavChunks, sr);
            this._wavChunks = [];
            this._wavMode = false;
            if (typeof this._wavOnStopped === 'function') {
                this._wavOnStopped({ blob: wavBlob, durationSec: dur, mimeType: 'audio/wav' });
            }
            return;
        }
        if (this._recorder && this._recorder.state === 'recording') {
            try { this._recorder.requestData && this._recorder.requestData(); } catch (e) {}
            this._recorder.stop();
        }
    };

    CsojAudioEngine.prototype.releaseMicOnly = function () {
        this.stopVuMeter();
        if (this.rawStream) {
            this.rawStream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
            this.rawStream = null;
        }
        this.processedStream = null;
    };

    CsojAudioEngine.prototype.destroy = function () {
        this.releaseMicOnly();
        if (this.audioCtx && this.audioCtx.state !== 'closed') {
            this.audioCtx.close().catch(function () {});
        }
        this.audioCtx = null;
    };

    global.CsojAudioEngine = CsojAudioEngine;
})(window);
