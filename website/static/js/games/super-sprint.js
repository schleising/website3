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
    /* Indianapolis-style oval: two long straights, two short straights and
       four quarter-circle corners. Corner centres sit LONG_HALF / SHORT_HALF
       in from the middle, so the long straights are 2 * LONG_HALF long, the
       short straights 2 * SHORT_HALF, and each corner has radius CORNER_R. */
    var LONG_HALF = 430;
    var SHORT_HALF = 190;
    var CORNER_R = 150;
    var ROAD_HALF_WIDTH = 72;
    var KERB_WIDTH = 12;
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
       nearest sample, which also gives lap progress for free. The oval is
       walked clockwise starting on the right-hand straight (sample 0, heading
       south), through the bottom-right, bottom-left, top-left and top-right
       corners. Corners are flagged so kerbs can be painted on them. */
    var cornerArc = (Math.PI / 2) * CORNER_R;
    var trackSegments = [
        { kind: "straight", x: TRACK_CX + LONG_HALF + CORNER_R, y: TRACK_CY, angle: Math.PI / 2, length: SHORT_HALF },
        { kind: "corner", cx: TRACK_CX + LONG_HALF, cy: TRACK_CY + SHORT_HALF, theta: 0, length: cornerArc },
        { kind: "straight", x: TRACK_CX + LONG_HALF, y: TRACK_CY + SHORT_HALF + CORNER_R, angle: Math.PI, length: 2 * LONG_HALF },
        { kind: "corner", cx: TRACK_CX - LONG_HALF, cy: TRACK_CY + SHORT_HALF, theta: Math.PI / 2, length: cornerArc },
        { kind: "straight", x: TRACK_CX - LONG_HALF - CORNER_R, y: TRACK_CY + SHORT_HALF, angle: -Math.PI / 2, length: 2 * SHORT_HALF },
        { kind: "corner", cx: TRACK_CX - LONG_HALF, cy: TRACK_CY - SHORT_HALF, theta: Math.PI, length: cornerArc },
        { kind: "straight", x: TRACK_CX - LONG_HALF, y: TRACK_CY - SHORT_HALF - CORNER_R, angle: 0, length: 2 * LONG_HALF },
        { kind: "corner", cx: TRACK_CX + LONG_HALF, cy: TRACK_CY - SHORT_HALF, theta: Math.PI * 1.5, length: cornerArc },
        { kind: "straight", x: TRACK_CX + LONG_HALF + CORNER_R, y: TRACK_CY - SHORT_HALF, angle: Math.PI / 2, length: SHORT_HALF }
    ];
    var trackLength = 0;
    for (var s = 0; s < trackSegments.length; s++) {
        trackSegments[s].start = trackLength;
        trackLength += trackSegments[s].length;
    }

    function pointAtDistance(distance) {
        var d = ((distance % trackLength) + trackLength) % trackLength;
        for (var i = 0; i < trackSegments.length; i++) {
            var seg = trackSegments[i];
            if (d < seg.start + seg.length || i === trackSegments.length - 1) {
                var local = d - seg.start;
                if (seg.kind === "straight") {
                    return {
                        x: seg.x + Math.cos(seg.angle) * local,
                        y: seg.y + Math.sin(seg.angle) * local,
                        angle: seg.angle,
                        corner: false
                    };
                }
                var theta = seg.theta + local / CORNER_R;
                return {
                    x: seg.cx + CORNER_R * Math.cos(theta),
                    y: seg.cy + CORNER_R * Math.sin(theta),
                    angle: theta + Math.PI / 2,
                    corner: true
                };
            }
        }
        return pointAtDistance(0);
    }

    var samples = [];
    for (var i = 0; i < SAMPLE_COUNT; i++) {
        samples.push(pointAtDistance((i / SAMPLE_COUNT) * trackLength));
    }

    var view = { scale: 1, offsetX: 0, offsetY: 0, dpr: 1, cssWidth: 0, cssHeight: 0 };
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
    var furnitureCanvas = null;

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

    /* Track furniture, pre-rendered once onto a transparent offscreen
       canvas and drawn between the grass and the road: a pit building and
       grandstand on the straights, trees inside and outside the oval, an
       infield lake and a small clubhouse. Deterministic so the circuit
       looks the same on every load. */
    function makeFurnitureCanvas() {
        var offscreen = document.createElement("canvas");
        offscreen.width = WORLD_W;
        offscreen.height = WORLD_H;
        var g = offscreen.getContext("2d");
        var rng = 987654321;
        function next() {
            rng = (rng * 1103515245 + 12345) % 2147483648;
            return rng / 2147483648;
        }
        function drawTree(x, y, r) {
            g.fillStyle = "#6b4423";
            g.fillRect(x - 2, y + r * 0.4, 4, r * 0.7);
            var shades = ["#2c7a33", "#35913a", "#276d2b"];
            for (var layer = 0; layer < 3; layer++) {
                g.fillStyle = shades[layer];
                g.beginPath();
                g.arc(x, y - layer * r * 0.28, r * (1 - layer * 0.18), 0, Math.PI * 2);
                g.fill();
            }
        }
        /* Infield trees: keep them clear of the run-off apron and the lake. */
        var attempts = 0;
        var placed = 0;
        while (placed < 60 && attempts < 600) {
            attempts++;
            var x = 340 + next() * 920;
            var y = 280 + next() * 440;
            if (nearestSample(x, y).distance < ROAD_HALF_WIDTH + 62) { continue; }
            if (((x - 800) / 150) * ((x - 800) / 150) + ((y - 500) / 90) * ((y - 500) / 90) < 1) { continue; }
            drawTree(x, y, 13 + next() * 9);
            placed++;
        }
        /* Trees outside the oval, along the left and right edges. */
        for (var side = 0; side < 2; side++) {
            for (var n = 0; n < 22; n++) {
                var tx = side === 0 ? 18 + next() * 92 : WORLD_W - 18 - next() * 92;
                var ty = 170 + next() * 660;
                drawTree(tx, ty, 12 + next() * 8);
            }
        }
        /* Infield lake. */
        g.fillStyle = "#3f7fb8";
        g.beginPath();
        g.ellipse(800, 500, 120, 62, 0, 0, Math.PI * 2);
        g.fill();
        g.fillStyle = "rgba(255,255,255,0.25)";
        g.beginPath();
        g.ellipse(770, 482, 55, 18, -0.3, 0, Math.PI * 2);
        g.fill();
        /* Infield clubhouse. */
        g.fillStyle = "#e8e2d4";
        g.fillRect(340, 478, 84, 44);
        g.fillStyle = "#8a4b2a";
        g.beginPath();
        g.moveTo(334, 478);
        g.lineTo(382, 448);
        g.lineTo(430, 478);
        g.closePath();
        g.fill();
        g.fillStyle = "#33475e";
        g.fillRect(352, 492, 14, 16);
        g.fillRect(392, 492, 14, 16);
        /* Pit building along the top straight. */
        g.fillStyle = "#d8dee6";
        g.fillRect(460, 14, 680, 40);
        g.fillStyle = "#2f4a66";
        g.fillRect(452, 8, 696, 12);
        g.fillStyle = "#f4f8fc";
        for (var w = 0; w < 18; w++) { g.fillRect(478 + w * 37, 26, 22, 12); }
        g.fillStyle = "#5a6675";
        for (var d = 0; d < 12; d++) { g.fillRect(478 + d * 55, 42, 38, 12); }
        g.fillStyle = "#d0342c";
        g.fillRect(770, 22, 60, 10);
        g.fillStyle = "#ffffff";
        g.font = "bold 8px sans-serif";
        g.textAlign = "center";
        g.fillText("PIT", 800, 30);
        /* Main grandstand along the bottom straight: stepped seating with
           spectators under a roof. */
        var seatColors = ["#c8d4e0", "#aebfd2", "#93aac2"];
        var specColors = ["#d0342c", "#e8b62a", "#2f6fd0", "#f4f8fc", "#2f9e5f", "#e67f22"];
        for (var tier = 0; tier < 3; tier++) {
            var ty2 = 950 + tier * 12;
            g.fillStyle = seatColors[tier];
            g.fillRect(480, ty2, 640, 12);
            for (var px = 492; px < 1112; px += 9) {
                g.fillStyle = specColors[Math.floor(next() * specColors.length)];
                g.fillRect(px, ty2 + 3, 4, 6);
            }
        }
        g.fillStyle = "#33475e";
        g.fillRect(472, 938, 656, 10);
        return offscreen;
    }

    function resize() {
        /* Entering fullscreen does not reliably fire a window resize, and the
           inline pixel size set here would otherwise stay at the windowed
           size. Size from the fullscreen element when one is active. */
        var host = document.fullscreenElement || window;
        view.cssWidth = host.clientWidth || window.innerWidth;
        view.cssHeight = host.clientHeight || window.innerHeight;
        view.dpr = window.devicePixelRatio || 1;
        canvas.width = Math.round(view.cssWidth * view.dpr);
        canvas.height = Math.round(view.cssHeight * view.dpr);
        canvas.style.width = view.cssWidth + "px";
        canvas.style.height = view.cssHeight + "px";
        view.scale = Math.min(view.cssWidth / WORLD_W, view.cssHeight / WORLD_H);
        view.offsetX = (view.cssWidth - WORLD_W * view.scale) / 2;
        view.offsetY = (view.cssHeight - WORLD_H * view.scale) / 2;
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
        var highSpeedGrip = 1 - 0.35 * clamp(Math.abs(car.speed) / MAX_SPEED, 0, 1);
        car.heading += 4.0 * speedFactor * highSpeedGrip * input.steer * dt;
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

    /* Red/white rumble strips flanking each corner: one on the outside of
       the corner and one at the apex. The track runs clockwise, so the apex
       side is the right-hand side of the heading. Blocks alternate colour
       every few samples for the classic striped look. */
    function drawCornerKerbs() {
        var offset = ROAD_HALF_WIDTH + KERB_WIDTH / 2;
        ctx.lineWidth = KERB_WIDTH;
        ctx.lineCap = "butt";
        for (var i = 0; i < SAMPLE_COUNT; i++) {
            var a = samples[i];
            var b = sampleAt(i + 1);
            if (!a.corner && !b.corner) { continue; }
            var angle = (a.angle + b.angle) / 2;
            var rightX = -Math.sin(angle);
            var rightY = Math.cos(angle);
            var block = Math.floor(i / 11) % 2 === 0;
            var color = block ? "#d0342c" : "#f4f8fc";
            for (var side = -1; side <= 1; side += 2) {
                ctx.strokeStyle = color;
                ctx.beginPath();
                ctx.moveTo(a.x + rightX * offset * side, a.y + rightY * offset * side);
                ctx.lineTo(b.x + rightX * offset * side, b.y + rightY * offset * side);
                ctx.stroke();
            }
        }
    }

    function traceEdge(offset) {
        ctx.beginPath();
        for (var i = 0; i <= SAMPLE_COUNT; i++) {
            var s = sampleAt(i);
            var nx = Math.cos(s.angle + Math.PI / 2);
            var ny = Math.sin(s.angle + Math.PI / 2);
            if (i === 0) { ctx.moveTo(s.x + nx * offset, s.y + ny * offset); }
            else { ctx.lineTo(s.x + nx * offset, s.y + ny * offset); }
        }
        ctx.closePath();
    }

    function drawTrack() {
        ctx.drawImage(grassCanvas, 0, 0);
        ctx.drawImage(furnitureCanvas, 0, 0);
        /* Gravel run-off apron around the whole circuit, under the kerbs. */
        traceCentreline();
        ctx.strokeStyle = "#b3a68f";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2 + 26;
        ctx.lineJoin = "round";
        ctx.stroke();
        drawCornerKerbs();
        traceCentreline();
        ctx.strokeStyle = "#2f333a";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2;
        ctx.stroke();
        traceEdge(ROAD_HALF_WIDTH - 3);
        ctx.strokeStyle = "#f4f8fc";
        ctx.lineWidth = 3;
        ctx.stroke();
        traceEdge(-(ROAD_HALF_WIDTH - 3));
        ctx.stroke();
        drawStartLine();
        drawStartGantry();
    }

    function drawStartGantry() {
        var s = samples[0];
        var half = ROAD_HALF_WIDTH + 9;
        ctx.save();
        ctx.translate(s.x, s.y);
        ctx.rotate(s.angle);
        ctx.fillStyle = "#8a95a3";
        ctx.fillRect(-3, -half - 3, 6, 6);
        ctx.fillRect(-3, half - 3, 6, 6);
        ctx.fillStyle = "#182338";
        ctx.fillRect(-7, -half, 14, half * 2);
        ctx.fillStyle = "#ffffff";
        ctx.font = "bold 11px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("START / FINISH", 0, 1);
        ctx.restore();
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
        /* Scale the world to fit the viewport; without view.scale the
           1600x1000 world is drawn 1:1 and cropped on smaller screens. */
        ctx.setTransform(view.dpr * view.scale, 0, 0, view.dpr * view.scale,
            view.offsetX * view.dpr, view.offsetY * view.dpr);
        ctx.fillStyle = "#1e3a24";
        ctx.fillRect(-view.offsetX / view.scale, -view.offsetY / view.scale,
            view.cssWidth / view.scale, view.cssHeight / view.scale);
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
    if (window.visualViewport) {
        window.visualViewport.addEventListener("resize", resize);
    }
    document.addEventListener("fullscreenchange", function () {
        /* The fullscreen element's size may not be final when the event
           fires, so re-size once now and once more on the next frame. */
        resize();
        requestAnimationFrame(resize);
        if (!document.fullscreenElement && gameState === "racing") { pauseRace(); }
    });
    document.addEventListener("webkitfullscreenchange", function () {
        resize();
        requestAnimationFrame(resize);
    });
    document.getElementById("sprint-mode-race").addEventListener("click", function () { setMode("race"); });
    document.getElementById("sprint-mode-demo").addEventListener("click", function () { setMode("demo"); });
    document.getElementById("sprint-start").addEventListener("click", startRace);
    document.getElementById("sprint-resume").addEventListener("click", resumeRace);
    document.getElementById("sprint-restart").addEventListener("click", startRace);
    document.getElementById("sprint-race-again").addEventListener("click", startRace);

    grassCanvas = makeGrassBackground();
    furnitureCanvas = makeFurnitureCanvas();
    setMode(mode);
    resetCars();
    resize();
    lastFrameAt = performance.now();
    requestAnimationFrame(tick);
})();
