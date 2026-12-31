/* Synthesized sound for Super Sprint: engine, countdown pips, crowd.
   No audio assets are shipped; everything is generated with the Web Audio
   API. The context is created lazily on the first user gesture (the Start
   button or Enter), because browsers refuse to start audio before one.
   Every method is a safe no-op until the context exists. */
(function () {
    "use strict";

    var ctx = null;
    var master = null;
    var muted = false;
    var noiseBuffer = null;

    var engineOscA = null;
    var engineOscB = null;
    var engineFilter = null;
    var engineGain = null;
    var engineRatio = 0;

    var crowdSource = null;
    var crowdGain = null;

    function ensure() {
        var AudioCtor = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtor) { return false; }
        if (!ctx) {
            try {
                ctx = new AudioCtor();
            } catch (error) {
                ctx = null;
                return false;
            }
            master = ctx.createGain();
            master.gain.value = muted ? 0 : 0.9;
            master.connect(ctx.destination);
        }
        if (ctx.state === "suspended") { ctx.resume(); }
        return true;
    }

    function setMuted(value) {
        muted = !!value;
        if (master && ctx) {
            master.gain.setTargetAtTime(muted ? 0 : 0.9, ctx.currentTime, 0.05);
        }
    }

    function isMuted() { return muted; }

    function isRunning() { return !!ctx && ctx.state === "running"; }

    function engineLevel() { return engineRatio; }

    function getNoiseBuffer() {
        if (!noiseBuffer) {
            var length = Math.floor(ctx.sampleRate * 2);
            noiseBuffer = ctx.createBuffer(1, length, ctx.sampleRate);
            var data = noiseBuffer.getChannelData(0);
            for (var i = 0; i < length; i++) {
                data[i] = Math.random() * 2 - 1;
            }
        }
        return noiseBuffer;
    }

    /* Two detuned oscillators through a low-pass filter: pitch and gain
       rise with the focus car's speed ratio (0..1+). */
    function setEngine(ratio, throttle) {
        if (!ctx || !master) { return; }
        ratio = Math.max(0, Math.min(1.2, ratio));
        engineRatio = ratio;
        if (!engineOscA) {
            engineOscA = ctx.createOscillator();
            engineOscA.type = "sawtooth";
            engineOscB = ctx.createOscillator();
            engineOscB.type = "square";
            engineFilter = ctx.createBiquadFilter();
            engineFilter.type = "lowpass";
            engineGain = ctx.createGain();
            engineGain.gain.value = 0;
            engineOscA.connect(engineFilter);
            engineOscB.connect(engineFilter);
            engineFilter.connect(engineGain);
            engineGain.connect(master);
            engineOscA.start();
            engineOscB.start();
        }
        /* Engine-like pitch stays low: a gentle exponential sweep from
           ~45 Hz idle to ~135 Hz at full speed, both oscillators in
           unison (B slightly detuned for thickness, not a fifth up). */
        var freq = 45 + Math.pow(ratio, 1.4) * 70;
        engineOscA.frequency.setTargetAtTime(freq, ctx.currentTime, 0.06);
        engineOscB.frequency.setTargetAtTime(freq, ctx.currentTime, 0.06);
        engineOscB.detune.setTargetAtTime(18, ctx.currentTime, 0.06);
        engineFilter.frequency.setTargetAtTime(200 + ratio * 600, ctx.currentTime, 0.06);
        engineGain.gain.setTargetAtTime(0.035 + ratio * 0.11 + (throttle ? 0.03 : 0), ctx.currentTime, 0.06);
    }

    function stopEngine() {
        engineRatio = 0;
        if (engineGain && ctx) {
            engineGain.gain.setTargetAtTime(0, ctx.currentTime, 0.1);
        }
    }

    function pip(final) {
        if (!ctx || !master) { return; }
        var osc = ctx.createOscillator();
        var gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = final ? 880 : 440;
        gain.gain.setValueAtTime(0, ctx.currentTime);
        gain.gain.linearRampToValueAtTime(0.25, ctx.currentTime + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + (final ? 0.4 : 0.15));
        osc.connect(gain);
        gain.connect(master);
        osc.start();
        osc.stop(ctx.currentTime + (final ? 0.45 : 0.2));
    }

    function go() {
        pip(true);
        cheer(0.5);
    }

    /* Crowd burst: several noise "voices", each band-passed at a
       different shout frequency (950-2900 Hz, no low rumble) and
       tremolo-modulated so it reads as many people shouting rather
       than one filtered noise blob. Each voice attacks at a slightly
       different time, sustains, then decays. */
    function cheer(intensity) {
        if (!ctx || !master) { return; }
        intensity = Math.max(0, Math.min(1, intensity));
        var startAt = ctx.currentTime;
        var duration = 2.0 + intensity * 2.2;
        var peak = 0.09 + intensity * 0.22;
        var voices = [
            { freq: 950, q: 1.4, weight: 1.0, attack: 0.12, lfoRate: 6.5 },
            { freq: 1450, q: 1.8, weight: 0.85, attack: 0.20, lfoRate: 8.3 },
            { freq: 2100, q: 1.6, weight: 0.60, attack: 0.28, lfoRate: 5.2 },
            { freq: 2900, q: 1.2, weight: 0.35, attack: 0.35, lfoRate: 9.1 }
        ];
        voices.forEach(function (voice) {
            var source = ctx.createBufferSource();
            source.buffer = getNoiseBuffer();
            source.playbackRate.value = 0.9 + Math.random() * 0.2;
            var band = ctx.createBiquadFilter();
            band.type = "bandpass";
            band.frequency.value = voice.freq * (0.92 + Math.random() * 0.16);
            band.Q.value = voice.q;
            var gain = ctx.createGain();
            var level = peak * voice.weight;
            gain.gain.setValueAtTime(0, startAt);
            gain.gain.linearRampToValueAtTime(level, startAt + voice.attack);
            gain.gain.setValueAtTime(level, startAt + duration * 0.45);
            gain.gain.exponentialRampToValueAtTime(0.001, startAt + duration);
            var lfo = ctx.createOscillator();
            lfo.frequency.value = voice.lfoRate;
            var lfoGain = ctx.createGain();
            lfoGain.gain.value = level * 0.45;
            lfo.connect(lfoGain);
            lfoGain.connect(gain.gain);
            source.connect(band);
            band.connect(gain);
            gain.connect(master);
            source.start(startAt);
            source.stop(startAt + duration + 0.1);
            lfo.start(startAt);
            lfo.stop(startAt + duration + 0.1);
        });
    }

    /* Quiet ambient crowd bed while racing. */
    function startCrowd() {
        if (!ctx || !master || crowdSource) { return; }
        crowdSource = ctx.createBufferSource();
        crowdSource.buffer = getNoiseBuffer();
        crowdSource.loop = true;
        var band = ctx.createBiquadFilter();
        band.type = "bandpass";
        band.frequency.value = 1300;
        band.Q.value = 1.0;
        crowdGain = ctx.createGain();
        crowdGain.gain.setValueAtTime(0, ctx.currentTime);
        crowdGain.gain.linearRampToValueAtTime(0.025, ctx.currentTime + 0.6);
        crowdSource.connect(band);
        band.connect(crowdGain);
        crowdGain.connect(master);
        crowdSource.start();
    }

    function stopCrowd() {
        if (!crowdSource || !ctx) { return; }
        var source = crowdSource;
        crowdSource = null;
        crowdGain.gain.setTargetAtTime(0, ctx.currentTime, 0.15);
        window.setTimeout(function () { source.stop(); }, 600);
    }

    function pause() {
        if (ctx && ctx.state === "running") { ctx.suspend(); }
    }

    function resume() {
        if (ctx && ctx.state === "suspended") { ctx.resume(); }
    }

    window.SprintAudio = {
        ensure: ensure,
        setMuted: setMuted,
        isMuted: isMuted,
        isRunning: isRunning,
        engineLevel: engineLevel,
        setEngine: setEngine,
        stopEngine: stopEngine,
        pip: pip,
        go: go,
        cheer: cheer,
        startCrowd: startCrowd,
        stopCrowd: stopCrowd,
        pause: pause,
        resume: resume
    };
})();

