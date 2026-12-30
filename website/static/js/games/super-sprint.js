/* Super Sprint: a top-down oval racer in the spirit of the arcade classic.
   Pure client-side canvas game. Four cars, three laps, one oval track.
   The player drives with the cursor keys; the other cars are computer
   controlled. In demo mode all four cars are computer controlled. */
(function () {
    "use strict";

    var WORLD_W = 1600;
    var WORLD_H = 1000;
    var TRACK_CX = 800;
    var TRACK_CY = 500;
    var TRACK_RX = 620;
    var TRACK_RY = 330;
    var ROAD_HALF_WIDTH = 52;
    var SAMPLE_COUNT = 720;
    var TOTAL_LAPS = 3;

    var MAX_SPEED = 430;
    var ACCEL = 290;
    var BRAKE_DECEL = 560;
    var GRASS_MAX_SPEED = 235;
    var CAR_RADIUS = 17;

    var canvas = document.getElementById("sprint-canvas");
    var ctx = canvas.getContext("2d");
    var hud = document.getElementById("sprint-hud");
    var hudPosition = document.getElementById("sprint-hud-position");
    var hudLap = document.getElementById("sprint-hud-lap");
    var hudTime = document.getElementById("sprint-hud-time");
    var hudSpeed = document.getElementById("sprint-hud-speed");
    var hudStandings = document.getElementById("sprint-hud-standings");
    var banner = document.getElementById("sprint-banner");
    var menuOverlay = document.getElementById("sprint-menu");
    var pauseOverlay = document.getElementById("sprint-pause");
    var resultsOverlay = document.getElementById("sprint-results");
    var resultsSummary = document.getElementById("sprint-results-summary");
    var resultsList = document.getElementById("sprint-results-list");

    /* Precompute the centreline as a polyline so cars can be located by
       nearest sample, which also gives lap progress for free. */
    var samples = [];
    for (var i = 0; i < SAMPLE_COUNT; i++) {
        var t = (i / SAMPLE_COUNT) * Math.PI * 2;
        samples.push({
            x: TRACK_CX + TRACK_RX * Math.cos(t),
            y: TRACK_CY + TRACK_RY * Math.sin(t),
            angle: Math.atan2(TRACK_RY * Math.cos(t), -TRACK_RX * Math.sin(t))
        });
    }

    var view = { scale: 1, offsetX: 0, offsetY: 0, dpr: 1 };
    var keys = { up: false, down: false, left: false, right: false };
    var cars = [];
    var gameState = "menu"; // menu | countdown | racing | paused | finished
    var mode = document.documentElement.dataset.gameMode === "demo" ? "demo" : "race";
    var countdownEndsAt = 0;
    var countdownShown = "";
    var raceStartedAt = 0;
    var raceTime = 0;
    var lastFrameAt = 0;
    var standingsTimer = 0;
    var grassCanvas = null;

    function clamp(value, min, max) {
        return Math.max(min, Math.min(max, value));
    }

    function wrapAngle(angle) {
        while (angle > Math.PI) { angle -= Math.PI * 2; }
        while (angle < -Math.PI) { angle += Math.PI * 2; }
        return angle;
    }

    function nearestSample(x, y) {
        var bestIndex = 0;
        var bestDistance = Infinity;
        for (var i = 0; i < SAMPLE_COUNT; i++) {
            var dx = samples[i].x - x;
            var dy = samples[i].y - y;
            var distance = dx * dx + dy * dy;
            if (distance < bestDistance) {
                bestDistance = distance;
                bestIndex = i;
            }
        }
        return { index: bestIndex, distance: Math.sqrt(bestDistance) };
    }

    function sampleAt(index) {
        return samples[((index % SAMPLE_COUNT) + SAMPLE_COUNT) % SAMPLE_COUNT];
    }

    function makeGrassBackground() {
        var offscreen = document.createElement("canvas");
        offscreen.width = WORLD_W;
        offscreen.height = WORLD_H;
        var g = offscreen.getContext("2d");
        g.fillStyle = "#2e6b34";
        g.fillRect(0, 0, WORLD_W, WORLD_H);
        var rng = 12345;
        for (var n = 0; n < 2600; n++) {
            rng = (rng * 1103515245 + 12345) % 2147483648;
            var x = rng % WORLD_W;
            rng = (rng * 1103515245 + 12345) % 2147483648;
            var y = rng % WORLD_H;
            g.fillStyle = rng % 2 === 0 ? "rgba(255,255,255,0.05)" : "rgba(0,0,0,0.08)";
            g.fillRect(x, y, 3, 3);
        }
        return offscreen;
    }

    function resize() {
        view.dpr = window.devicePixelRatio || 1;
        canvas.width = Math.round(window.innerWidth * view.dpr);
        canvas.height = Math.round(window.innerHeight * view.dpr);
        canvas.style.width = window.innerWidth + "px";
        canvas.style.height = window.innerHeight + "px";
        view.scale = Math.min(window.innerWidth / WORLD_W, window.innerHeight / WORLD_H);
        view.offsetX = (window.innerWidth - WORLD_W * view.scale) / 2;
        view.offsetY = (window.innerHeight - WORLD_H * view.scale) / 2;
    }
    var CAR_DEFS = [
        { name: "You", color: "#d0342c", dark: "#8f1d18", isPlayer: true, skill: 1.0, maxSpeed: MAX_SPEED },
        { name: "Rival 1", color: "#2f6fd0", dark: "#1d4a8f", isPlayer: false, skill: 0.97, maxSpeed: 418 },
        { name: "Rival 2", color: "#e8b62a", dark: "#a87f12", isPlayer: false, skill: 0.93, maxSpeed: 402 },
        { name: "Rival 3", color: "#2f9e5f", dark: "#1d6b40", isPlayer: false, skill: 0.89, maxSpeed: 388 }
    ];

    function offsetFromCentre(spot, lateral) {
        return {
            x: spot.x + Math.cos(spot.angle + Math.PI / 2) * lateral,
            y: spot.y + Math.sin(spot.angle + Math.PI / 2) * lateral
        };
    }

    function resetCars() {
        cars = [];
        var slots = [
            { back: 20, lateral: -24 },
            { back: 20, lateral: 24 },
            { back: 32, lateral: -24 },
            { back: 32, lateral: 24 }
        ];
        for (var i = 0; i < CAR_DEFS.length; i++) {
            var spot = sampleAt(-slots[i].back);
            var position = offsetFromCentre(spot, slots[i].lateral);
            cars.push({
                def: CAR_DEFS[i],
                index: i,
                x: position.x,
                y: position.y,
                heading: spot.angle,
                speed: 0,
                sampleIndex: SAMPLE_COUNT - slots[i].back,
                lap: 1,
                finished: false,
                finishTime: 0,
                crossedStart: false,
                lastCrossAt: -10,
                onTrack: true,
                wobblePhase: i * 1.7,
                wobbleFreq: 0.6 + i * 0.13,
                lapStartedAt: 0
            });
        }
    }

    function aiInput(car, now) {
        var lookAhead = Math.max(5, Math.round((car.speed * 0.4 + 55) / 4.24));
        var target = sampleAt(car.sampleIndex + lookAhead);
        var wobble = Math.sin(now * car.wobbleFreq + car.wobblePhase) * 9;
        var offsetX = Math.cos(target.angle + Math.PI / 2) * wobble;
        var offsetY = Math.sin(target.angle + Math.PI / 2) * wobble;
        var desired = Math.atan2(target.y + offsetY - car.y, target.x + offsetX - car.x);
        var diff = wrapAngle(desired - car.heading);
        var steer = clamp(diff * 2.4, -1, 1);
        var targetSpeed = car.def.maxSpeed;
        if (Math.abs(diff) > 0.95) { targetSpeed = 150; }
        else if (Math.abs(diff) > 0.55) { targetSpeed = 225; }
        else if (Math.abs(diff) > 0.3) { targetSpeed = 305; }
        for (var i = 0; i < cars.length; i++) {
            var other = cars[i];
            if (other === car || other.finished) { continue; }
            var dx = other.x - car.x;
            var dy = other.y - car.y;
            var ahead = dx * Math.cos(car.heading) + dy * Math.sin(car.heading);
            var side = Math.abs(dx * -Math.sin(car.heading) + dy * Math.cos(car.heading));
            if (ahead > 0 && side < 26 && Math.hypot(dx, dy) < 46) {
                targetSpeed = Math.min(targetSpeed, other.speed * 0.92);
            }
        }
        return { throttle: car.speed < targetSpeed, brake: car.speed > targetSpeed + 12, steer: steer };
    }

    function playerInput() {
        return { throttle: keys.up, brake: keys.down, steer: (keys.left ? -1 : 0) + (keys.right ? 1 : 0) };
    }
    function updateCar(car, input, dt, now) {
        if (car.finished) {
            car.speed = Math.max(0, car.speed - 200 * dt);
        } else if (input.throttle) {
            car.speed += ACCEL * (car.def.isPlayer ? 1 : car.def.skill) * dt;
        } else if (input.brake) {
            car.speed = Math.max(0, car.speed - BRAKE_DECEL * dt);
        } else {
            car.speed = Math.max(0, car.speed - car.speed * 0.35 * dt - 18 * dt);
        }
        var located = nearestSample(car.x, car.y);
        car.onTrack = located.distance <= ROAD_HALF_WIDTH + 4;
        var limit = car.onTrack ? car.def.maxSpeed : GRASS_MAX_SPEED;
        if (car.speed > limit) {
            car.speed = Math.max(limit, car.speed - (car.onTrack ? 140 : 420) * dt);
        }
        var speedFactor = clamp(Math.abs(car.speed) / 130, 0, 1);
        var highSpeedGrip = 1 - 0.45 * clamp(Math.abs(car.speed) / MAX_SPEED, 0, 1);
        car.heading += 2.5 * speedFactor * highSpeedGrip * input.steer * dt;
        car.x += Math.cos(car.heading) * car.speed * dt;
        car.y += Math.sin(car.heading) * car.speed * dt;

        var found = nearestSample(car.x, car.y);
        if (found.distance <= ROAD_HALF_WIDTH + 4 &&
            car.sampleIndex > SAMPLE_COUNT - 40 && found.index < 40 && !car.finished &&
            now - car.lastCrossAt > 3) {
            car.lastCrossAt = now;
            car.lapStartedAt = now;
            if (car.crossedStart) {
                car.lap += 1;
                if (car.lap > TOTAL_LAPS) {
                    car.finished = true;
                    car.finishTime = raceTime;
                }
            } else {
                car.crossedStart = true;
            }
        }
        car.sampleIndex = found.index;
        car.onTrack = found.distance <= ROAD_HALF_WIDTH + 4;
    }

    function resolveCollisions() {
        for (var i = 0; i < cars.length; i++) {
            for (var j = i + 1; j < cars.length; j++) {
                var a = cars[i];
                var b = cars[j];
                var dx = b.x - a.x;
                var dy = b.y - a.y;
                var distance = Math.hypot(dx, dy);
                if (distance > 0 && distance < CAR_RADIUS * 2) {
                    var push = (CAR_RADIUS * 2 - distance) / 2;
                    var nx = dx / distance;
                    var ny = dy / distance;
                    a.x -= nx * push;
                    a.y -= ny * push;
                    b.x += nx * push;
                    b.y += ny * push;
                    var shared = (a.speed + b.speed) / 2;
                    a.speed = shared;
                    b.speed = shared;
                }
            }
        }
    }

    function standings() {
        return cars.slice().sort(function (a, b) {
            if (a.finished && b.finished) { return a.finishTime - b.finishTime; }
            if (a.finished) { return -1; }
            if (b.finished) { return 1; }
            if (a.lap !== b.lap) { return b.lap - a.lap; }
            return b.sampleIndex - a.sampleIndex;
        });
    }

    function formatTime(seconds) {
        if (!isFinite(seconds) || seconds <= 0) { return "0:00.0"; }
        var minutes = Math.floor(seconds / 60);
        var rest = seconds - minutes * 60;
        return minutes + ":" + (rest < 10 ? "0" : "") + rest.toFixed(1);
    }
    function traceCentreline() {
        ctx.beginPath();
        ctx.moveTo(samples[0].x, samples[0].y);
        for (var i = 1; i <= SAMPLE_COUNT; i++) {
            var s = sampleAt(i);
            ctx.lineTo(s.x, s.y);
        }
        ctx.closePath();
    }

    function drawStartLine() {
        var start = samples[0];
        ctx.save();
        ctx.translate(start.x, start.y);
        ctx.rotate(start.angle);
        var cell = 10;
        for (var row = 0; row < 2; row++) {
            for (var col = 0; col < Math.ceil(ROAD_HALF_WIDTH * 2 / cell); col++) {
                ctx.fillStyle = (row + col) % 2 === 0 ? "#f4f8fc" : "#182338";
                ctx.fillRect(-cell, -ROAD_HALF_WIDTH + row * cell * 2, cell, cell * 2);
            }
        }
        ctx.restore();
    }

    function drawTrack() {
        ctx.drawImage(grassCanvas, 0, 0);
        traceCentreline();
        ctx.strokeStyle = "#e8eef6";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2 + 8;
        ctx.lineJoin = "round";
        ctx.stroke();
        traceCentreline();
        ctx.strokeStyle = "#3a3f46";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2;
        ctx.stroke();
        traceCentreline();
        ctx.setLineDash([30, 28]);
        ctx.strokeStyle = "#f4f8fc";
        ctx.lineWidth = 4;
        ctx.stroke();
        ctx.setLineDash([]);
        drawStartLine();
    }

    function drawCar(car) {
        ctx.save();
        ctx.translate(car.x, car.y);
        ctx.rotate(car.heading);
        ctx.fillStyle = "rgba(0,0,0,0.3)";
        ctx.fillRect(-15, -7, 34, 18);
        ctx.fillStyle = "#111111";
        ctx.fillRect(-14, -13, 9, 6);
        ctx.fillRect(-14, 7, 9, 6);
        ctx.fillRect(7, -13, 9, 6);
        ctx.fillRect(7, 7, 9, 6);
        ctx.fillStyle = car.def.color;
        ctx.beginPath();
        ctx.roundRect(-18, -9, 36, 18, 6);
        ctx.fill();
        ctx.fillStyle = car.def.dark;
        ctx.fillRect(-6, -7, 13, 14);
        ctx.fillStyle = "#cfe2f5";
        ctx.fillRect(-4, -6, 6, 12);
        ctx.fillStyle = car.def.dark;
        ctx.fillRect(-20, -12, 4, 24);
        if (car.def.isPlayer && mode === "race") {
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 2;
            ctx.beginPath();
            ctx.arc(0, 0, 24, 0, Math.PI * 2);
            ctx.stroke();
        }
        ctx.restore();
    }

    function draw() {
        ctx.setTransform(view.dpr, 0, 0, view.dpr, view.offsetX * view.dpr, view.offsetY * view.dpr);
        ctx.fillStyle = "#1e3a24";
        ctx.fillRect(-view.offsetX / view.scale, -view.offsetY / view.scale,
            window.innerWidth / view.scale, window.innerHeight / view.scale);
        drawTrack();
        var ordered = cars.slice().sort(function (a, b) { return a.index - b.index; });
        for (var i = 0; i < ordered.length; i++) {
            drawCar(ordered[i]);
        }
    }

    function updateHud() {
        var focus = mode === "demo" ? standings()[0] : cars[0];
        if (!focus) { return; }
        var rank = standings().indexOf(focus) + 1;
        hudPosition.textContent = mode === "demo" ? "Leader P" + rank : "P" + rank;
        hudLap.textContent = "Lap " + Math.min(focus.lap, TOTAL_LAPS) + "/" + TOTAL_LAPS;
        hudTime.textContent = formatTime(raceTime);
        hudSpeed.textContent = Math.round(focus.speed * 0.16) + " mph";
    }
    function showBanner(text) {
        if (text === "") {
            banner.hidden = true;
            banner.textContent = "";
        } else {
            banner.hidden = false;
            banner.textContent = text;
        }
        countdownShown = text;
    }

    function setMode(nextMode) {
        mode = nextMode === "demo" ? "demo" : "race";
        document.documentElement.dataset.gameMode = mode;
        document.getElementById("sprint-mode-race").setAttribute("aria-pressed", String(mode === "race"));
        document.getElementById("sprint-mode-demo").setAttribute("aria-pressed", String(mode === "demo"));
    }

    function requestFullscreen() {
        if (!document.fullscreenElement && document.documentElement.requestFullscreen) {
            document.documentElement.requestFullscreen().catch(function () {
                /* Fullscreen is a nicety: the game fills the viewport anyway. */
            });
        }
    }

    function startRace() {
        resetCars();
        raceTime = 0;
        standingsTimer = 0;
        menuOverlay.hidden = true;
        pauseOverlay.hidden = true;
        resultsOverlay.hidden = true;
        hud.hidden = false;
        hudStandings.textContent = "";
        countdownEndsAt = performance.now() + 3600;
        gameState = "countdown";
        requestFullscreen();
    }

    function pauseRace() {
        if (gameState !== "racing" && gameState !== "countdown") { return; }
        gameState = "paused";
        pauseOverlay.hidden = false;
    }

    function resumeRace() {
        if (gameState !== "paused") { return; }
        pauseOverlay.hidden = true;
        gameState = "racing";
    }

    function finishRace() {
        gameState = "finished";
        showBanner("");
        var finalOrder = standings();
        var winner = finalOrder[0];
        if (mode === "demo") {
            resultsSummary.textContent = winner.def.name + " wins the demo in " + formatTime(winner.finishTime) + ".";
        } else {
            resultsSummary.textContent = (winner.def.isPlayer ? "You win!" : winner.def.name + " wins.") +
                " Final time " + formatTime(winner.finishTime) + ".";
        }
        resultsList.textContent = "";
        finalOrder.forEach(function (car, position) {
            var item = document.createElement("li");
            item.textContent = (position + 1) + ". " + car.def.name +
                (car.finished ? " — " + formatTime(car.finishTime)
                    : " — lap " + Math.min(car.lap, TOTAL_LAPS) + "/" + TOTAL_LAPS);
            resultsList.appendChild(item);
        });
        resultsOverlay.hidden = false;
    }

    function updateStandingsText() {
        var order = standings();
        var parts = [];
        for (var i = 0; i < order.length; i++) {
            parts.push((i + 1) + ". " + order[i].def.name);
        }
        hudStandings.textContent = parts.join("  ·  ");
    }
    function tick(now) {
        var dt = Math.min((now - lastFrameAt) / 1000, 0.05);
        lastFrameAt = now;
        if (gameState === "countdown") {
            var remaining = countdownEndsAt - now;
            var label = remaining > 2600 ? "3" : remaining > 1600 ? "2" : remaining > 600 ? "1" : "GO!";
            if (label !== countdownShown) { showBanner(label); }
            if (remaining <= 0) {
                showBanner("");
                gameState = "racing";
                raceStartedAt = now;
                for (var i = 0; i < cars.length; i++) { cars[i].lapStartedAt = now; }
            }
        } else if (gameState === "racing") {
            raceTime = (now - raceStartedAt) / 1000;
            var nowSeconds = now / 1000;
            for (var j = 0; j < cars.length; j++) {
                var car = cars[j];
                var input = mode === "demo" || !car.def.isPlayer ? aiInput(car, nowSeconds) : playerInput();
                updateCar(car, input, dt, nowSeconds);
            }
            resolveCollisions();
            standingsTimer += dt;
            if (standingsTimer >= 0.2) {
                standingsTimer = 0;
                updateStandingsText();
            }
            var focusCar = mode === "demo" ? standings()[0] : cars[0];
            if (focusCar && focusCar.finished) { finishRace(); }
        }
        draw();
        if (gameState === "racing" || gameState === "countdown" || gameState === "finished") {
            updateHud();
        }
        requestAnimationFrame(tick);
    }

    function onKey(event) {
        var key = event.key;
        var handled = true;
        if (key === "ArrowUp" || key === "w") { keys.up = true; }
        else if (key === "ArrowDown" || key === "s") { keys.down = true; }
        else if (key === "ArrowLeft" || key === "a") { keys.left = true; }
        else if (key === "ArrowRight" || key === "d") { keys.right = true; }
        else if (key === "p" || key === "P") {
            if (gameState === "racing" || gameState === "countdown") { pauseRace(); }
            else if (gameState === "paused") { resumeRace(); }
        } else if (key === "Enter" && gameState === "menu") {
            startRace();
        } else {
            handled = false;
        }
        if (handled) { event.preventDefault(); }
    }

    function onKeyUp(event) {
        if (event.key === "ArrowUp" || event.key === "w") { keys.up = false; }
        else if (event.key === "ArrowDown" || event.key === "s") { keys.down = false; }
        else if (event.key === "ArrowLeft" || event.key === "a") { keys.left = false; }
        else if (event.key === "ArrowRight" || event.key === "d") { keys.right = false; }
    }

    document.addEventListener("keydown", onKey);
    document.addEventListener("keyup", onKeyUp);
    window.addEventListener("resize", resize);
    document.addEventListener("fullscreenchange", function () {
        if (!document.fullscreenElement && gameState === "racing") { pauseRace(); }
    });
    document.getElementById("sprint-mode-race").addEventListener("click", function () { setMode("race"); });
    document.getElementById("sprint-mode-demo").addEventListener("click", function () { setMode("demo"); });
    document.getElementById("sprint-start").addEventListener("click", startRace);
    document.getElementById("sprint-resume").addEventListener("click", resumeRace);
    document.getElementById("sprint-restart").addEventListener("click", startRace);
    document.getElementById("sprint-race-again").addEventListener("click", startRace);

    grassCanvas = makeGrassBackground();
    setMode(mode);
    resetCars();
    resize();
    lastFrameAt = performance.now();
    requestAnimationFrame(tick);
})();
