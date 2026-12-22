/**
 * CSOJ LMS Cross-Browser Speaking Audio Engine (v2)
 * Key fixes & features:
 * - Hardware/Browser DSP: echoCancellation, noiseSuppression, autoGainControl
 * - Web Audio DSP Pipeline: High-Pass Filter (95Hz hum/fan cut) -> Speech Presence (3kHz)
 *   -> Adjustable GainNode (1.0x - 4.0x) -> DynamicsCompressorNode (anti-clipping)
 * - CRITICAL FIX: Uses a FRESH AudioContext starting at t=0.000s for every recording session
 *   so WebM/MP4 timestamps always begin at 0s (prevents silent first playback on Chrome/Edge!).
 * - No timeslice chunk fragmentation on short recordings + safe 16-bit Mono WAV PCM fallback.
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
        view.setUint16(20, 1, true);
        view.setUint16(22, 1, true);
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
     * Build a fresh DSP chain on a brand-new AudioContext (starts cleanly at t = 0.000s).
     */
    function buildFreshDspPipeline(rawStream, gainValue, noiseFilterOn) {
        var AudioCtx = global.AudioContext || global.webkitAudioContext;
        if (!AudioCtx || !rawStream) return null;
        try {
            var ctx = new AudioCtx();
            if (ctx.state === 'suspended') ctx.resume().catch(function () {});

            var source = ctx.createMediaStreamSource(rawStream);

            var highPass = ctx.createBiquadFilter();
            highPass.type = 'highpass';
            highPass.frequency.value = noiseFilterOn ? 95 : 20;
            highPass.Q.value = 0.707;

            var clarity = ctx.createBiquadFilter();
            clarity.type = 'peaking';
            clarity.frequency.value = 3000;
            clarity.Q.value = 1.0;
            clarity.gain.value = noiseFilterOn ? 2.5 : 0;

            var gain = ctx.createGain();
            gain.gain.value = Math.max(0.5, Math.min(4.0, gainValue));

            var compressor = ctx.createDynamicsCompressor();
            compressor.threshold.value = -16;
            compressor.knee.value = 18;
            compressor.ratio.value = 4;
            compressor.attack.value = 0.005;
            compressor.release.value = 0.12;

            var analyser = ctx.createAnalyser();
            analyser.fftSize = 256;

            source.connect(highPass);
            highPass.connect(clarity);
            clarity.connect(gain);
            gain.connect(compressor);
            compressor.connect(analyser);

            var dest = (typeof ctx.createMediaStreamDestination === 'function')
                ? ctx.createMediaStreamDestination()
                : null;
            if (dest) compressor.connect(dest);

            return {
                ctx: ctx,
                source: source,
                highPass: highPass,
                clarity: clarity,
                gain: gain,
                compressor: compressor,
                analyser: analyser,
                dest: dest,
                stream: dest ? dest.stream : rawStream
            };
        } catch (err) {
            return null;
        }
    }

    /**
     * Shared reliable audio player helper that fixes Chrome WebM Infinity duration & first-play silence.
     * Pre-fetches the audio URL into a local Blob URL when needed and resolves duration cleanly.
     */
    function prepareAudioElementForPlayback(audioEl, url, knownDurationSec, onReady) {
        if (!audioEl || !url) return;
        audioEl.pause();
        audioEl.currentTime = 0;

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
                    // Classic Chrome WebM duration fix: seek far, let browser compute real duration, then reset to 0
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

        // If it's a remote/server URL (not blob:), pre-fetch full bytes into a Blob URL so seeking & play #1 are instant!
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
        this.monitorPipe = null;   // Used for live VU meter during Step 1 mic check
        this.recPipe = null;       // Fresh t=0.000s pipeline created for each recording!

        this.gainValue = 1.5;
        this.noiseFilterOn = true;
        this.selectedDeviceId = '';

        this._recorder = null;
        this._chunks = [];
        this._wavProc = null;
        this._wavChunks = [];
        this._wavMode = false;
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

    CsojAudioEngine.prototype._closePipe = function (pipe) {
        if (!pipe) return;
        try { if (pipe.source) pipe.source.disconnect(); } catch (e) {}
        try { if (pipe.ctx && pipe.ctx.state !== 'closed') pipe.ctx.close().catch(function () {}); } catch (e) {}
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
            return navigator.mediaDevices.getUserMedia({ audio: true });
        }).then(function (stream) {
            self.rawStream = stream;
            self.monitorPipe = buildFreshDspPipeline(stream, self.gainValue, self.noiseFilterOn);
            return {
                stream: (self.monitorPipe && self.monitorPipe.stream) || self.rawStream,
                trackLabel: (stream.getAudioTracks()[0] && stream.getAudioTracks()[0].label) || 'Micro mặc định'
            };
        });
    };

    CsojAudioEngine.prototype.setGain = function (val) {
        this.gainValue = Math.max(0.5, Math.min(4.0, parseFloat(val) || 1.0));
        [this.monitorPipe, this.recPipe].forEach(function (pipe) {
            if (pipe && pipe.gain && pipe.ctx) {
                pipe.gain.gain.setTargetAtTime(this.gainValue, pipe.ctx.currentTime, 0.02);
            }
        }, this);
    };

    CsojAudioEngine.prototype.setNoiseFilter = function (enabled) {
        this.noiseFilterOn = !!enabled;
        [this.monitorPipe, this.recPipe].forEach(function (pipe) {
            if (pipe && pipe.highPass && pipe.ctx) {
                pipe.highPass.frequency.setTargetAtTime(this.noiseFilterOn ? 95 : 20, pipe.ctx.currentTime, 0.02);
            }
            if (pipe && pipe.clarity && pipe.ctx) {
                pipe.clarity.gain.setTargetAtTime(this.noiseFilterOn ? 2.5 : 0, pipe.ctx.currentTime, 0.02);
            }
        }, this);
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
        var ps = [];
        [this.monitorPipe, this.recPipe].forEach(function (pipe) {
            if (pipe && pipe.ctx && pipe.ctx.state === 'suspended') {
                ps.push(pipe.ctx.resume().catch(function () {}));
            }
        });
        return Promise.all(ps);
    };

    CsojAudioEngine.prototype.startVuMeter = function (barElement, clipElement) {
        this.stopVuMeter();
        this._vuBarEl = barElement;
        this._vuClipEl = clipElement;
        var pipe = this.recPipe || this.monitorPipe;
        if (!pipe || !pipe.analyser || !barElement) return;

        var analyser = pipe.analyser;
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
        if (this._wavMode) return !!this._wavProc;
        return !!(this._recorder && this._recorder.state === 'recording');
    };

    CsojAudioEngine.prototype.startRecording = function (onStopped) {
        if (!this.rawStream) throw new Error('Micro chưa được kích hoạt.');
        if (this.isRecording()) this.stopRecording();

        // Create a BRAND-NEW AudioContext at t = 0.000s so MediaRecorder timestamps ALWAYS start at 0s!
        this._closePipe(this.recPipe);
        this.recPipe = buildFreshDspPipeline(this.rawStream, this.gainValue, this.noiseFilterOn);
        var streamToRecord = (this.recPipe && this.recPipe.stream) || this.rawStream;

        if (this._vuBarEl) {
            this.startVuMeter(this._vuBarEl, this._vuClipEl);
        }

        this._recStartMs = Date.now();
        this._chunks = [];
        this._wavChunks = [];
        this._wavMode = false;

        var self = this;
        var mime = pickBestMimeType();

        if (global.MediaRecorder) {
            try {
                var options = { audioBitsPerSecond: 64000 };
                if (mime) options.mimeType = mime;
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
                    self._closePipe(self.recPipe);
                    self.recPipe = null;
                    if (self._vuBarEl) self.startVuMeter(self._vuBarEl, self._vuClipEl);
                    if (typeof onStopped === 'function') {
                        onStopped({ blob: blob, durationSec: dur, mimeType: finalMime });
                    }
                };
                // Start without timeslice -> produces a single clean contiguous media container with accurate timestamps!
                this._recorder.start();
                return;
            } catch (err) {
                // Fall through to pure Web Audio WAV PCM recorder
            }
        }

        // Pure Web Audio 16-bit Mono WAV PCM fallback
        if (this.recPipe && this.recPipe.ctx && this.recPipe.compressor && typeof this.recPipe.ctx.createScriptProcessor === 'function') {
            this._wavMode = true;
            this._wavOnStopped = onStopped;
            this._wavProc = this.recPipe.ctx.createScriptProcessor(4096, 1, 1);
            this._wavProc.onaudioprocess = function (ev) {
                self._wavChunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
            };
            this.recPipe.compressor.connect(this._wavProc);
            this._wavProc.connect(this.recPipe.ctx.destination);
            return;
        }
        throw new Error('Trình duyệt không hỗ trợ ghi âm.');
    };

    CsojAudioEngine.prototype.stopRecording = function () {
        if (this._wavMode && this._wavProc) {
            try { if (this.recPipe && this.recPipe.compressor) this.recPipe.compressor.disconnect(this._wavProc); } catch (e) {}
            try { this._wavProc.disconnect(); } catch (e) {}
            this._wavProc = null;
            var dur = Math.max(1, Math.round((Date.now() - this._recStartMs) / 1000));
            var sr = (this.recPipe && this.recPipe.ctx && this.recPipe.ctx.sampleRate) || 44100;
            var wavBlob = encodeWavMono16(this._wavChunks, sr);
            this._wavChunks = [];
            this._wavMode = false;
            this._closePipe(this.recPipe);
            this.recPipe = null;
            if (this._vuBarEl) this.startVuMeter(this._vuBarEl, this._vuClipEl);
            if (typeof this._wavOnStopped === 'function') {
                this._wavOnStopped({ blob: wavBlob, durationSec: dur, mimeType: 'audio/wav' });
            }
            return;
        }
        if (this._recorder && this._recorder.state === 'recording') {
            this._recorder.stop();
        }
    };

    CsojAudioEngine.prototype.releaseMicOnly = function () {
        this.stopVuMeter();
        this._closePipe(this.recPipe);
        this.recPipe = null;
        this._closePipe(this.monitorPipe);
        this.monitorPipe = null;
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
