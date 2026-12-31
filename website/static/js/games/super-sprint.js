/* Super Sprint: a top-down racer in the spirit of the arcade classic.
   Pure client-side canvas game. Four cars, three laps, four circuits.
   The player drives with the cursor keys; the other cars are computer
   controlled. In demo mode all four cars are computer controlled.
   One circuit crosses over itself: one straight is built as a bridge
   deck, drawn above the ground-level road beneath it. */
(function () {
    "use strict";

    var WORLD_W = 1600;
    var WORLD_H = 1000;
    var ROAD_HALF_WIDTH = 72;
    var KERB_WIDTH = 12;
    var SAMPLE_COUNT = 720;
    var TOTAL_LAPS = 3;

    var MAX_SPEED = 430;
    var ACCEL = 290;
    var BRAKE_DECEL = 560;
    var REVERSE_ACCEL = 170;
    var REVERSE_MAX_SPEED = 90;
    var GRASS_MAX_SPEED = 120;
    var CAR_RADIUS = 17;
    var CAR_WIDTH = 20;
    /* A car counts as on track while its centre stays within the asphalt
       (plus a little slack for the discrete centreline samples). It may
       stray at most one car width beyond the asphalt edge before the
       wall pushes it back onto the margin. */
    var ON_TRACK_LIMIT = ROAD_HALF_WIDTH + 4;
    var TRACK_LIMIT = ROAD_HALF_WIDTH + CAR_WIDTH;

    var canvas = document.getElementById("sprint-canvas");
    var ctx = canvas.getContext("2d");
    var hud = document.getElementById("sprint-hud");
    var hudPosition = document.getElementById("sprint-hud-position");
    var hudLap = document.getElementById("sprint-hud-lap");
    var hudTime = document.getElementById("sprint-hud-time");
    var hudSpeed = document.getElementById("sprint-hud-speed");
    var hudStandings = document.getElementById("sprint-hud-standings");
    var banner = document.getElementById("sprint-banner");
    var lapBanner = document.getElementById("sprint-lap-banner");
    var lapBannerHideAt = 0;
    var finishBanner = document.getElementById("sprint-finish-banner");
    var finishBannerHideAt = 0;
    var confettiContainer = document.getElementById("sprint-confetti");
    var confettiTimer = 0;
    var menuOverlay = document.getElementById("sprint-menu");
    var pauseOverlay = document.getElementById("sprint-pause");
    var resultsOverlay = document.getElementById("sprint-results");
    var resultsSummary = document.getElementById("sprint-results-summary");
    var resultsList = document.getElementById("sprint-results-list");
    var soundButton = document.getElementById("sprint-sound-toggle");

    /* Circuits are authored as closed polygons of [x, y, cornerRadius]
       vertices. Every vertex is filleted into a circular corner, so a
       circuit is just a list of straights and corners of any radius and
       turn direction, and it always closes. bridgeEdges lists the polygon
       edges whose straight is built as an elevated bridge deck. */
    var TRACKS = [
        { id: "indy", name: "Indy Oval", bridgeEdges: [],
          vertices: [[1380, 160, 150], [220, 160, 150], [220, 840, 150], [1380, 840, 150]] },
        { id: "club", name: "Club Circuit", bridgeEdges: [],
          vertices: [[1290, 150, 130], [1290, 770, 150], [330, 770, 130],
                     [330, 420, 90], [620, 420, 90], [620, 150, 90]] },
        { id: "coastal", name: "Coastal", bridgeEdges: [],
          vertices: [[330, 160, 140], [330, 840, 120], [640, 840, 100],
                     [640, 380, 100], [950, 380, 100], [950, 840, 120],
                     [1260, 840, 140], [1260, 160, 130]] },
        { id: "figure-eight", name: "Figure Eight (bridge)", bridgeEdges: [1],
          vertices: [[220, 180, 120], [480, 180, 90], [1120, 820, 90], [1380, 820, 120],
                     [1380, 180, 120], [1120, 180, 90], [480, 820, 90], [220, 820, 120]] }
    ];
    var currentTrack = TRACKS[0];
    var trackSegments = [];
    var trackLength = 0;
    var samples = [];
    /* Start / finish sits three quarters of the way along the longest
       ground-level straight that runs clear of any bridge deck, so the
       grid never starts on a corner or hidden under a deck.
       startDistance is in track-distance units, startIndex the nearest
       sample. */
    var startDistance = 0;
    var startIndex = 0;

    /* Fillet each polygon vertex into a circular corner, then alternate
       straight / corner segments. A corner stores its centre, the angle
       of its first point and a sign (+1 for a right-hand turn, -1 for a
       left-hand turn), so pointAtDistance can walk either turn direction. */
    function buildTrackSegments(def) {
        var n = def.vertices.length;
        var edges = [];
        for (var i = 0; i < n; i++) {
            var a = def.vertices[i];
            var b = def.vertices[(i + 1) % n];
            var edgeDx = b[0] - a[0];
            var edgeDy = b[1] - a[1];
            var edgeLength = Math.hypot(edgeDx, edgeDy);
            edges.push({ ux: edgeDx / edgeLength, uy: edgeDy / edgeLength });
        }
        var fillets = [];
        for (var v = 0; v < n; v++) {
            var u = edges[(v - 1 + n) % n];
            var w = edges[v];
            var sweep = Math.atan2(u.ux * w.uy - u.uy * w.ux, u.ux * w.ux + u.uy * w.uy);
            var radius = def.vertices[v][2];
            var tangent = radius * Math.tan(Math.abs(sweep) / 2);
            var startX = def.vertices[v][0] - u.ux * tangent;
            var startY = def.vertices[v][1] - u.uy * tangent;
            var sign = sweep >= 0 ? 1 : -1;
            var heading = Math.atan2(u.uy, u.ux);
            var normalX = -Math.sin(heading);
            var normalY = Math.cos(heading);
            var cx = startX + sign * normalX * radius;
            var cy = startY + sign * normalY * radius;
            fillets.push({
                startX: startX, startY: startY,
                endX: def.vertices[v][0] + w.ux * tangent,
                endY: def.vertices[v][1] + w.uy * tangent,
                cx: cx, cy: cy,
                phi: Math.atan2(startY - cy, startX - cx),
                sign: sign, r: radius,
                length: radius * Math.abs(sweep)
            });
        }
        var built = [];
        for (var j = 0; j < n; j++) {
            var prev = fillets[(j - 1 + n) % n];
            var cur = fillets[j];
            var straightDx = cur.startX - prev.endX;
            var straightDy = cur.startY - prev.endY;
            built.push({
                kind: "straight", x: prev.endX, y: prev.endY,
                angle: Math.atan2(straightDy, straightDx),
                length: Math.hypot(straightDx, straightDy),
                elevated: def.bridgeEdges.indexOf((j - 1 + n) % n) !== -1
            });
            built.push({
                kind: "corner", cx: cur.cx, cy: cur.cy, phi: cur.phi,
                sign: cur.sign, r: cur.r, length: cur.length, elevated: false
            });
        }
        return built;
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
                        angle: seg.angle, corner: false, elevated: seg.elevated
                    };
                }
                var phi = seg.phi + seg.sign * local / seg.r;
                return {
                    x: seg.cx + seg.r * Math.cos(phi),
                    y: seg.cy + seg.r * Math.sin(phi),
                    angle: phi + seg.sign * Math.PI / 2, corner: true, elevated: seg.elevated
                };
            }
        }
        return pointAtDistance(0);
    }

    /* Closest points between two straights' centrelines, as the
       distance plus the parameters s and t (0..1) along each segment
       (Ericson's segment-segment closest point). */
    function closestSegmentParams(a, b) {
        function clamp01(v) { return Math.max(0, Math.min(1, v)); }
        function dot(x1, y1, x2, y2) { return x1 * x2 + y1 * y2; }
        var ax = a.x, ay = a.y;
        var bx = a.x + Math.cos(a.angle) * a.length, by = a.y + Math.sin(a.angle) * a.length;
        var cx = b.x, cy = b.y;
        var dx = b.x + Math.cos(b.angle) * b.length, dy = b.y + Math.sin(b.angle) * b.length;
        var d1x = bx - ax, d1y = by - ay;
        var d2x = dx - cx, d2y = dy - cy;
        var rx = ax - cx, ry = ay - cy;
        var aLen = dot(d1x, d1y, d1x, d1y);
        var eLen = dot(d2x, d2y, d2x, d2y);
        var f = dot(d2x, d2y, rx, ry);
        var s, t;
        if (aLen <= 1e-12 && eLen <= 1e-12) {
            return { distance: Math.hypot(rx, ry), s: 0, t: 0 };
        }
        if (aLen <= 1e-12) {
            s = 0; t = clamp01(f / eLen);
        } else {
            var c = dot(d1x, d1y, rx, ry);
            if (eLen <= 1e-12) {
                t = 0; s = clamp01(-c / aLen);
            } else {
                var bCross = dot(d1x, d1y, d2x, d2y);
                var denom = aLen * eLen - bCross * bCross;
                s = denom > 1e-12 ? clamp01((bCross * f - c * eLen) / denom) : 0;
                t = (bCross * s + f) / eLen;
                if (t < 0) { t = 0; s = clamp01(-c / aLen); }
                else if (t > 1) { t = 1; s = clamp01((bCross - c) / aLen); }
            }
        }
        return {
            distance: Math.hypot(ax + s * d1x - (cx + t * d2x), ay + s * d1y - (cy + t * d2y)),
            s: s, t: t
        };
    }

    /* True when a ground-level straight runs beneath a bridge deck, so
       grid cars placed on it would be hidden under the deck. Only a
       closest approach well inside both segments counts: straights
       that merely run past the deck's end fillets come close near an
       endpoint, not underneath the deck. */
    function passesUnderBridge(seg) {
        for (var i = 0; i < trackSegments.length; i++) {
            var other = trackSegments[i];
            if (other.kind !== "straight" || !other.elevated) { continue; }
            var closest = closestSegmentParams(seg, other);
            if (closest.distance < 2 * ROAD_HALF_WIDTH &&
                closest.s > 0.05 && closest.s < 0.95 &&
                closest.t > 0.05 && closest.t < 0.95) {
                return true;
            }
        }
        return false;
    }

    /* Rebuild every piece of track-dependent state: centreline, samples
       and the pre-rendered grass / furniture canvases. Called at startup
       and whenever the player picks a different circuit. */
    function buildTrack(def) {
        currentTrack = def;
        trackSegments = buildTrackSegments(def);
        trackLength = 0;
        for (var s = 0; s < trackSegments.length; s++) {
            trackSegments[s].start = trackLength;
            trackLength += trackSegments[s].length;
        }
        samples = [];
        for (var i = 0; i < SAMPLE_COUNT; i++) {
            samples.push(pointAtDistance((i / SAMPLE_COUNT) * trackLength));
        }
        var longestStraight = null;
        for (var k = 0; k < trackSegments.length; k++) {
            var seg = trackSegments[k];
            if (seg.kind === "straight" && !seg.elevated && !passesUnderBridge(seg) &&
                (!longestStraight || seg.length > longestStraight.length)) {
                longestStraight = seg;
            }
        }
        startDistance = longestStraight ? longestStraight.start + longestStraight.length * 0.75 : 0;
        startIndex = Math.round((startDistance / trackLength) * SAMPLE_COUNT) % SAMPLE_COUNT;
        grassCanvas = makeGrassBackground();
        furnitureCanvas = makeFurnitureCanvas();
    }

    var view = { scale: 1, offsetX: 0, offsetY: 0, dpr: 1, cssWidth: 0, cssHeight: 0 };
    var keys = { up: false, down: false, left: false, right: false };
    var cars = [];
    var gameState = "menu"; // menu | countdown | racing | paused | finished
    /* Race mode needs a keyboard, so touch-only / small-screen devices
       get Demo mode only. A coarse primary pointer (phones, tablets)
       always counts; a touch-capable narrow window counts too, but a
       wide touchscreen desktop (fine pointer) can still race. */
    var isMobileDevice = window.matchMedia("(pointer: coarse)").matches ||
        ("ontouchstart" in window && window.innerWidth < 768);
    var mode = isMobileDevice || document.documentElement.dataset.gameMode === "demo" ? "demo" : "race";
    var countdownEndsAt = 0;
    var countdownShown = "";
    var goHideAt = 0;
    var pausedFrom = null;
    var wasPlayerFirst = false;
    var soundMuted = readStoredMute();

    function audio() {
        return typeof SprintAudio !== "undefined" ? SprintAudio : null;
    }

    function readStoredMute() {
        try { return window.localStorage.getItem("super-sprint-muted") === "1"; }
        catch (error) { return false; }
    }

    function storeMute() {
        try { window.localStorage.setItem("super-sprint-muted", soundMuted ? "1" : "0"); }
        catch (error) { /* Private mode etc.: the toggle still works for this session. */ }
    }

    function applyMute() {
        storeMute();
        var a = audio();
        if (a) { a.setMuted(soundMuted); }
        if (soundButton) {
            soundButton.textContent = soundMuted ? "🔇" : "🔊";
            soundButton.setAttribute("aria-pressed", String(soundMuted));
            soundButton.setAttribute("aria-label", soundMuted ? "Unmute sound" : "Mute sound");
        }
    }

    function toggleMute() {
        soundMuted = !soundMuted;
        applyMute();
    }
    var pausedAt = 0;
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

    /* Locate a car near its previous sample. Searching only a window
       around the last known index keeps lap progress continuous and, on
       bridge circuits, stops a car at the crossing being snapped to the
       road underneath it. */
    function nearestSampleNear(x, y, centreIndex) {
        var bestIndex = centreIndex;
        var bestDistance = Infinity;
        for (var offset = -48; offset <= 48; offset++) {
            var index = ((centreIndex + offset) % SAMPLE_COUNT + SAMPLE_COUNT) % SAMPLE_COUNT;
            var dx = samples[index].x - x;
            var dy = samples[index].y - y;
            var distance = dx * dx + dy * dy;
            if (distance < bestDistance) {
                bestDistance = distance;
                bestIndex = index;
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
       canvas and drawn between the grass and the road. Built from the
       current circuit's centreline so it works for every layout: trees
       scattered clear of the run-off apron, a lake only where the middle
       of the world is far from the road, and a pit building plus
       grandstand auto-placed along the longest straight when there is
       room. Deterministic so a circuit looks the same on every load. */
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
        /* Trees anywhere in the world that is clear of the run-off apron,
           on both sides of every circuit. */
        var attempts = 0;
        var placed = 0;
        while (placed < 150 && attempts < 2400) {
            attempts++;
            var tx = 26 + next() * (WORLD_W - 52);
            var ty = 26 + next() * (WORLD_H - 52);
            if (nearestSample(tx, ty).distance < ROAD_HALF_WIDTH + 48) { continue; }
            drawTree(tx, ty, 12 + next() * 9);
            placed++;
        }
        /* A lake in the middle of the world, but only on circuits that
           leave room for one. */
        if (nearestSample(800, 500).distance > ROAD_HALF_WIDTH + 170) {
            g.fillStyle = "#3f7fb8";
            g.beginPath();
            g.ellipse(800, 500, 120, 62, 0, 0, Math.PI * 2);
            g.fill();
            g.fillStyle = "rgba(255,255,255,0.25)";
            g.beginPath();
            g.ellipse(770, 482, 55, 18, -0.3, 0, Math.PI * 2);
            g.fill();
        }
        /* Buildings are drawn in a frame centred on the building, x along
           the straight and y along its normal (positive away from the
           road for the side being built). */
        function drawPitBuilding(cx, cy, angle, len, flip) {
            var f = flip ? -1 : 1;
            g.save();
            g.translate(cx, cy);
            g.rotate(angle);
            g.fillStyle = "#2f4a66";
            g.fillRect(-len / 2 - 4, 27 * f - 10, len + 8, 10);
            g.fillStyle = "#d8dee6";
            g.fillRect(-len / 2, -21, len, 42);
            g.fillStyle = "#f4f8fc";
            for (var w = 0; w * 37 < len - 30; w++) { g.fillRect(-len / 2 + 18 + w * 37, -11 * f - 1, 22, 12); }
            g.fillStyle = "#5a6675";
            for (var d = 0; d * 55 < len - 40; d++) { g.fillRect(-len / 2 + 18 + d * 55, 9 * f - 3, 38, 12); }
            g.fillStyle = "#d0342c";
            g.fillRect(-30, 24 * f - 10, 60, 10);
            g.fillStyle = "#ffffff";
            g.font = "bold 8px sans-serif";
            g.textAlign = "center";
            g.textBaseline = "middle";
            g.fillText("PIT", 0, 18 * f);
            g.restore();
        }
        function drawGrandstand(cx, cy, angle, len, flip) {
            var f = flip ? -1 : 1;
            var seatColors = ["#c8d4e0", "#aebfd2", "#93aac2"];
            var specColors = ["#d0342c", "#e8b62a", "#2f6fd0", "#f4f8fc", "#2f9e5f", "#e67f22"];
            g.save();
            g.translate(cx, cy);
            g.rotate(angle);
            for (var tier = 0; tier < 3; tier++) {
                var tierY = (-24 + tier * 12) * f;
                g.fillStyle = seatColors[tier];
                g.fillRect(-len / 2, tierY, len, 12);
                for (var px = -len / 2 + 12; px < len / 2 - 10; px += 9) {
                    g.fillStyle = specColors[Math.floor(next() * specColors.length)];
                    g.fillRect(px, tierY + 3, 4, 6);
                }
            }
            g.fillStyle = "#33475e";
            g.fillRect(-len / 2 - 4, 32 * f - 8, len + 8, 8);
            g.restore();
        }
        /* Set a pit building and a grandstand along long ground-level
           straights, longest first. A side is used only when the whole
           building rectangle stays clear of the world edge and of every
           part of the circuit (other straights pass close on some
           layouts). */
        var candidates = [];
        for (var si = 0; si < trackSegments.length; si++) {
            var candidate = trackSegments[si];
            if (candidate.kind === "straight" && !candidate.elevated &&
                candidate.length >= 340) {
                candidates.push(candidate);
            }
        }
        candidates.sort(function (a, b) { return b.length - a.length; });
        var pitPlaced = false;
        var standPlaced = false;
        for (var ci = 0; ci < candidates.length && !(pitPlaced && standPlaced); ci++) {
            var straight = candidates[ci];
            var buildLen = Math.min(straight.length - 90, 640);
            var dirX = Math.cos(straight.angle);
            var dirY = Math.sin(straight.angle);
            var normX = Math.cos(straight.angle + Math.PI / 2);
            var normY = Math.sin(straight.angle + Math.PI / 2);
            for (var side = 0; side < 2 && !(pitPlaced && standPlaced); side++) {
                if (side === 0 && pitPlaced) { continue; }
                if (side === 1 && standPlaced) { continue; }
                var sign = side === 0 ? 1 : -1;
                var bx = straight.x + dirX * (45 + buildLen / 2) + normX * sign * 122;
                var by = straight.y + dirY * (45 + buildLen / 2) + normY * sign * 122;
                var fits = true;
                for (var probe = 0; probe < 8; probe++) {
                    var ax = (probe % 4 === 0 || probe % 4 === 3 ? -1 : 1) * (buildLen / 2 + 6);
                    var ay = (probe < 4 ? -1 : 1) * 32;
                    if (probe === 1) { ax = 0; }
                    if (probe === 5) { ax = 0; }
                    if (probe === 2) { ay = 0; }
                    if (probe === 6) { ay = 0; }
                    var px = bx + dirX * ax + normX * ay;
                    var py = by + dirY * ax + normY * ay;
                    if (px < 8 || px > WORLD_W - 8 || py < 8 || py > WORLD_H - 8 ||
                        nearestSample(px, py).distance < ROAD_HALF_WIDTH + KERB_WIDTH + 2) {
                        fits = false;
                    }
                }
                if (!fits) { continue; }
                if (side === 0) { drawPitBuilding(bx, by, straight.angle, buildLen, sign < 0); pitPlaced = true; }
                else { drawGrandstand(bx, by, straight.angle, buildLen, sign < 0); standPlaced = true; }
            }
        }
        return offscreen;
    }

    function resize() {
        view.cssWidth = window.innerWidth;
        view.cssHeight = window.innerHeight;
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

    /* Fake F1-flavoured driver names; three (or four in demo) are
       picked at random for every race. All invented — no real drivers. */
    var DRIVER_NAMES = [
        "Lando Norgrip", "Charles LeClown", "Fernando Alonsopants",
        "Mick Handover", "George Gearbox", "Lewis Hamblin",
        "Max Velocità", "Carlos Sainzless", "Pierre Gaslyer",
        "Esteban Oconcar", "Daniel Ricciardio", "Valtteri Bottasnap",
        "Sergio Perezoso", "Alex Albonnana", "Charles LeClerk",
        "Logan Sargeantin", "Liam Lawsoness", "Franco Colapintoast",
        "Ollie Bearmanly", "Yuki Tsunodamite", "Zhou Guanyumart",
        "Nicholas Latifish", "Kevin Magnussin", "Lance Strollin",
        "Nico Hülkenburger", "Bobby Fullerbrush", "Chad Pitlane",
        "Rusty Brakejob", "Terry Throttle", "Debbie Debris"
    ];

    /* The player's car takes the logged-in username; anonymous
       sessions (or a missing/blank value) fall back to "You". */
    var playerName = (document.documentElement.dataset.playerName || "").trim() || "You";

    function pickDriverNames(count) {
        var pool = DRIVER_NAMES.slice();
        for (var i = pool.length - 1; i > 0; i--) {
            var j = Math.floor(Math.random() * (i + 1));
            var swap = pool[i];
            pool[i] = pool[j];
            pool[j] = swap;
        }
        return pool.slice(0, count);
    }

    function assignDriverNames() {
        if (mode === "demo") {
            var demoNames = pickDriverNames(CAR_DEFS.length);
            for (var i = 0; i < CAR_DEFS.length; i++) {
                CAR_DEFS[i].name = demoNames[i];
            }
        } else {
            CAR_DEFS[0].name = playerName;
            var rivalNames = pickDriverNames(CAR_DEFS.length - 1);
            for (var r = 0; r < rivalNames.length; r++) {
                CAR_DEFS[r + 1].name = rivalNames[r];
            }
        }
    }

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
            var spot = sampleAt(startIndex - slots[i].back);
            var position = offsetFromCentre(spot, slots[i].lateral);
            cars.push({
                def: CAR_DEFS[i],
                index: i,
                x: position.x,
                y: position.y,
                heading: spot.angle,
                speed: 0,
                sampleIndex: ((startIndex - slots[i].back) % SAMPLE_COUNT + SAMPLE_COUNT) % SAMPLE_COUNT,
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
    /* Hard wall: push a car back onto the margin (TRACK_LIMIT from the
       centreline) if it has strayed more than one car width off the
       track. The heading is left alone, so the car slides along the
       margin instead of bouncing. */
    function clampToTrack(car) {
        var found = nearestSampleNear(car.x, car.y, car.sampleIndex);
        car.sampleIndex = found.index;
        car.onTrack = found.distance <= ON_TRACK_LIMIT;
        if (found.distance > TRACK_LIMIT) {
            var spot = sampleAt(found.index);
            var scale = TRACK_LIMIT / found.distance;
            car.x = spot.x + (car.x - spot.x) * scale;
            car.y = spot.y + (car.y - spot.y) * scale;
        }
    }

    function updateCar(car, input, dt, now) {
        if (car.finished) {
            car.speed = Math.max(0, car.speed - 200 * dt);
        } else if (input.throttle) {
            car.speed += ACCEL * (car.def.isPlayer ? 1 : car.def.skill) * dt;
        } else if (input.brake) {
            /* Braking past a standstill engages reverse, capped low. */
            if (car.speed > 0) {
                car.speed = Math.max(0, car.speed - BRAKE_DECEL * dt);
            } else {
                car.speed = Math.max(-REVERSE_MAX_SPEED, car.speed - REVERSE_ACCEL * dt);
            }
        } else if (car.speed >= 0) {
            car.speed = Math.max(0, car.speed - car.speed * 0.35 * dt - 18 * dt);
        } else {
            car.speed = Math.min(0, car.speed - car.speed * 0.35 * dt + 18 * dt);
        }
        var located = nearestSampleNear(car.x, car.y, car.sampleIndex);
        car.onTrack = located.distance <= ON_TRACK_LIMIT;
        var limit = car.onTrack ? car.def.maxSpeed : GRASS_MAX_SPEED;
        if (car.speed > limit) {
            car.speed = Math.max(limit, car.speed - (car.onTrack ? 140 : 900) * dt);
        }
        /* Signed, so steering inverts in reverse as it should. */
        var speedFactor = clamp(car.speed / 130, -1, 1);
        var highSpeedGrip = 1 - 0.35 * clamp(Math.abs(car.speed) / MAX_SPEED, 0, 1);
        var grip = car.onTrack ? highSpeedGrip : highSpeedGrip * 0.55;
        car.heading += 4.0 * speedFactor * grip * input.steer * dt;
        car.x += Math.cos(car.heading) * car.speed * dt;
        car.y += Math.sin(car.heading) * car.speed * dt;

        var found = nearestSampleNear(car.x, car.y, car.sampleIndex);
        var prevFromStart = (car.sampleIndex - startIndex + SAMPLE_COUNT) % SAMPLE_COUNT;
        var newFromStart = (found.index - startIndex + SAMPLE_COUNT) % SAMPLE_COUNT;
        if (found.distance <= ON_TRACK_LIMIT &&
            prevFromStart > SAMPLE_COUNT - 40 && newFromStart < 40 && !car.finished &&
            now - car.lastCrossAt > 3) {
            car.lastCrossAt = now;
            car.lapStartedAt = now;
            if (car.crossedStart) {
                car.lap += 1;
                if (car.lap > TOTAL_LAPS) {
                    car.finished = true;
                    car.finishTime = raceTime;
                    /* The player's position is final the moment they cross:
                       finished cars always rank ahead of unfinished ones. */
                    if (car.def.isPlayer && mode === "race") {
                        showFinishBanner(car, now);
                    }
                } else if (car.def.isPlayer && mode === "race") {
                    showLapBanner("Lap " + car.lap + " of " + TOTAL_LAPS, now);
                }
            } else {
                car.crossedStart = true;
                if (car.def.isPlayer && mode === "race") {
                    showLapBanner("Lap 1 of " + TOTAL_LAPS, now);
                }
            }
        }
        car.sampleIndex = found.index;
        clampToTrack(car);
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
    /* Stroke each contiguous run of samples with the given elevation
       flag as its own path, so the ground road and the bridge deck can
       be drawn in separate passes with ground cars in between. Each run
       is extended by one sample at each end, so neighbouring runs share
       the boundary sample and meet exactly: stopping at the last sample
       with the run's flag leaves a one-sample gap with butt caps where
       the bridge deck joins the curves. */
    function traceRuns(elevated) {
        ctx.beginPath();
        var inRun = false;
        for (var i = 0; i <= SAMPLE_COUNT; i++) {
            var s = sampleAt(i);
            if (s.elevated !== elevated) {
                if (inRun) {
                    ctx.lineTo(s.x, s.y);
                    inRun = false;
                }
                continue;
            }
            if (!inRun) {
                ctx.moveTo(s.x, s.y);
                inRun = true;
            } else {
                ctx.lineTo(s.x, s.y);
            }
        }
    }

    function traceEdgeRun(elevated, offset) {
        ctx.beginPath();
        var inRun = false;
        for (var i = 0; i <= SAMPLE_COUNT; i++) {
            var s = sampleAt(i);
            var nx = Math.cos(s.angle + Math.PI / 2);
            var ny = Math.sin(s.angle + Math.PI / 2);
            if (s.elevated !== elevated) {
                if (inRun) {
                    ctx.lineTo(s.x + nx * offset, s.y + ny * offset);
                    inRun = false;
                }
                continue;
            }
            if (!inRun) {
                ctx.moveTo(s.x + nx * offset, s.y + ny * offset);
                inRun = true;
            } else {
                ctx.lineTo(s.x + nx * offset, s.y + ny * offset);
            }
        }
    }

    /* First and last samples of each elevated run, for the support piers. */
    function elevatedRuns() {
        var runs = [];
        var current = null;
        for (var i = 0; i <= SAMPLE_COUNT; i++) {
            var s = sampleAt(i);
            if (s.elevated) {
                if (!current) { current = { first: s, last: s }; runs.push(current); }
                else { current.last = s; }
            } else {
                current = null;
            }
        }
        return runs;
    }

    function drawStartLine() {
        var start = sampleAt(startIndex);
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

    /* Rumble strips flanking each corner, one on each side. Ground
       corners get red/white; bridge corners get yellow/black. Blocks
       alternate colour every few samples for the striped look. */
    function drawCornerKerbs(elevated) {
        var offset = ROAD_HALF_WIDTH + KERB_WIDTH / 2;
        ctx.lineWidth = KERB_WIDTH;
        ctx.lineCap = "butt";
        for (var i = 0; i < SAMPLE_COUNT; i++) {
            var a = samples[i];
            var b = sampleAt(i + 1);
            /* Include the boundary segment joining this run to the next
               one, so kerbs do not stop one sample short of the corner. */
            if (a.elevated !== elevated && b.elevated !== elevated) { continue; }
            if (!a.corner && !b.corner) { continue; }
            var angle = (a.angle + b.angle) / 2;
            var rightX = -Math.sin(angle);
            var rightY = Math.cos(angle);
            var block = Math.floor(i / 11) % 2 === 0;
            var color = elevated ? (block ? "#e8b62a" : "#182338") : (block ? "#d0342c" : "#f4f8fc");
            for (var side = -1; side <= 1; side += 2) {
                ctx.strokeStyle = color;
                ctx.beginPath();
                ctx.moveTo(a.x + rightX * offset * side, a.y + rightY * offset * side);
                ctx.lineTo(b.x + rightX * offset * side, b.y + rightY * offset * side);
                ctx.stroke();
            }
        }
    }

    function drawGroundTrack() {
        ctx.drawImage(grassCanvas, 0, 0);
        ctx.drawImage(furnitureCanvas, 0, 0);
        /* Gravel run-off apron around the ground-level circuit, under
           the kerbs. The bridge deck has no apron of its own. */
        traceRuns(false);
        ctx.strokeStyle = "#b3a68f";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2 + 26;
        ctx.lineJoin = "round";
        ctx.stroke();
        drawCornerKerbs(false);
        traceRuns(false);
        ctx.strokeStyle = "#2f333a";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2;
        ctx.stroke();
        traceEdgeRun(false, ROAD_HALF_WIDTH - 3);
        ctx.strokeStyle = "#f4f8fc";
        ctx.lineWidth = 3;
        ctx.stroke();
        traceEdgeRun(false, -(ROAD_HALF_WIDTH - 3));
        ctx.stroke();
        drawStartLine();
        drawStartGantry();
    }

    /* The bridge: support piers, a soft shadow, a lighter concrete deck,
       edge lines, kerbs and parapets. Drawn after the ground cars so the
       deck passes over them, and the bridge cars are drawn after it. */
    function drawBridge() {
        var runs = elevatedRuns();
        if (runs.length === 0) { return; }
        for (var r = 0; r < runs.length; r++) {
            var ends = [runs[r].first, runs[r].last];
            for (var e = 0; e < ends.length; e++) {
                var s = ends[e];
                var nx = Math.cos(s.angle + Math.PI / 2);
                var ny = Math.sin(s.angle + Math.PI / 2);
                for (var side = -1; side <= 1; side += 2) {
                    ctx.fillStyle = "#4a5058";
                    ctx.fillRect(s.x + nx * (ROAD_HALF_WIDTH - 6) * side - 5,
                                 s.y + ny * (ROAD_HALF_WIDTH - 6) * side + 4, 10, 26);
                }
            }
        }
        ctx.save();
        ctx.translate(5, 9);
        traceRuns(true);
        ctx.strokeStyle = "rgba(0,0,0,0.35)";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2;
        ctx.lineJoin = "round";
        ctx.stroke();
        ctx.restore();
        traceRuns(true);
        ctx.strokeStyle = "#454b54";
        ctx.lineWidth = ROAD_HALF_WIDTH * 2;
        ctx.stroke();
        drawCornerKerbs(true);
        traceEdgeRun(true, ROAD_HALF_WIDTH - 3);
        ctx.strokeStyle = "#f4f8fc";
        ctx.lineWidth = 3;
        ctx.stroke();
        traceEdgeRun(true, -(ROAD_HALF_WIDTH - 3));
        ctx.stroke();
        traceEdgeRun(true, ROAD_HALF_WIDTH + 7);
        ctx.strokeStyle = "#8a95a3";
        ctx.lineWidth = 6;
        ctx.stroke();
        traceEdgeRun(true, -(ROAD_HALF_WIDTH + 7));
        ctx.stroke();
    }

    function drawStartGantry() {
        var s = sampleAt(startIndex);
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
        /* Heading west would mirror the text, so flip it back; the
           gantry bar is symmetric, so a half turn changes nothing. */
        if (Math.cos(s.angle) < 0) { ctx.rotate(Math.PI); }
        ctx.fillText("START / FINISH", 0, 1);
        ctx.restore();
    }

    function drawCar(car) {
        ctx.save();
        /* The player's car pulses from opaque to partially transparent
           through the start countdown, then stays fully opaque. */
        if (car.def.isPlayer && mode === "race" && gameState === "countdown") {
            ctx.globalAlpha = 0.45 + 0.55 * (0.5 + 0.5 * Math.sin(performance.now() / 120));
        }
        ctx.translate(car.x, car.y);
        ctx.rotate(car.heading);
        /* Soft shadow, nudged back and to the side. */
        ctx.fillStyle = "rgba(0,0,0,0.3)";
        ctx.beginPath();
        ctx.roundRect(-22, -8, 46, 16, 7);
        ctx.fill();
        /* Four exposed tyres, wider than the chassis. */
        ctx.fillStyle = "#101010";
        ctx.beginPath();
        ctx.roundRect(8, -14, 11, 5, 2); ctx.fill();
        ctx.roundRect(8, 9, 11, 5, 2); ctx.fill();
        ctx.beginPath();
        ctx.roundRect(-19, -15, 11, 6, 2); ctx.fill();
        ctx.roundRect(-19, 9, 11, 6, 2); ctx.fill();
        /* Front wing, with endplates. */
        ctx.fillStyle = car.def.dark;
        ctx.fillRect(20, -11, 4, 22);
        ctx.fillStyle = "#111111";
        ctx.fillRect(23, -12, 2, 24);
        ctx.fillRect(20, -12, 2, 4);
        ctx.fillRect(20, 8, 2, 4);
        /* Nose cone tapering to the front, with the team stripe. */
        ctx.fillStyle = car.def.color;
        ctx.beginPath();
        ctx.moveTo(20, 0);
        ctx.lineTo(10, -4.5);
        ctx.lineTo(4, -5.5);
        ctx.lineTo(4, 5.5);
        ctx.lineTo(10, 4.5);
        ctx.closePath();
        ctx.fill();
        ctx.fillStyle = car.def.dark;
        ctx.fillRect(12, -1.5, 6, 3);
        /* Sidepods. */
        ctx.fillStyle = car.def.color;
        ctx.fillRect(-11, -9.5, 15, 4);
        ctx.fillRect(-11, 5.5, 15, 4);
        ctx.fillStyle = car.def.dark;
        ctx.fillRect(-11, -9.5, 4, 4);
        ctx.fillRect(-11, 5.5, 4, 4);
        /* Engine cover, then the rear wing on a pylon. */
        ctx.fillStyle = car.def.dark;
        ctx.beginPath();
        ctx.moveTo(4, -5.5);
        ctx.lineTo(-20, -4.5);
        ctx.lineTo(-20, 4.5);
        ctx.lineTo(4, 5.5);
        ctx.closePath();
        ctx.fill();
        ctx.fillStyle = car.def.color;
        ctx.fillRect(-20, -4.5, 6, 9);
        ctx.fillStyle = "#111111";
        ctx.fillRect(-19, -2, 2, 4);
        ctx.fillStyle = car.def.dark;
        ctx.fillRect(-24, -12, 4, 24);
        /* Cockpit opening, driver helmet and halo. */
        ctx.fillStyle = "#1a1a1a";
        ctx.beginPath();
        ctx.roundRect(-6, -4.5, 9, 9, 4);
        ctx.fill();
        ctx.fillStyle = "#f2f2f2";
        ctx.beginPath();
        ctx.arc(-3.5, 0, 3.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = "#e4572e";
        ctx.beginPath();
        ctx.arc(-3.5, 0, 3.2, -2.4, -0.7);
        ctx.arc(-3.5, 0, 1.6, -0.7, -2.4, true);
        ctx.closePath();
        ctx.fill();
        ctx.strokeStyle = "#d9d9d9";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(-2.5, 0, 5.4, Math.PI * 0.55, Math.PI * 1.45);
        ctx.stroke();
        /* Airbox intake ahead of the cockpit. */
        ctx.fillStyle = "#111111";
        ctx.fillRect(3, -2.5, 3, 5);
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
        drawGroundTrack();
        var ordered = cars.slice().sort(function (a, b) { return a.index - b.index; });
        for (var i = 0; i < ordered.length; i++) {
            if (!sampleAt(ordered[i].sampleIndex).elevated) { drawCar(ordered[i]); }
        }
        drawBridge();
        for (var j = 0; j < ordered.length; j++) {
            if (sampleAt(ordered[j].sampleIndex).elevated) { drawCar(ordered[j]); }
        }
    }

    function updateHud() {
        var focus = mode === "demo" ? standings()[0] : cars[0];
        if (!focus) { return; }
        var rank = standings().indexOf(focus) + 1;
        hudPosition.textContent = mode === "demo" ? "Leader P" + rank : "P" + rank;
        hudLap.textContent = "Lap " + Math.min(focus.lap, TOTAL_LAPS) + "/" + TOTAL_LAPS;
        hudTime.textContent = formatTime(raceTime);
        hudSpeed.textContent = Math.round(Math.abs(focus.speed) * 0.16) + " mph";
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

    function showLapBanner(text, nowSeconds) {
        lapBanner.textContent = text;
        lapBanner.hidden = false;
        lapBannerHideAt = nowSeconds + 1.8;
    }

    function ordinal(position) {
        if (position === 1) { return "1st"; }
        if (position === 2) { return "2nd"; }
        if (position === 3) { return "3rd"; }
        return position + "th";
    }

    function launchConfetti() {
        var colors = ["#ffe066", "#d0342c", "#2f6fd0", "#2f9e5f", "#f4f8fc", "#e67f22"];
        confettiContainer.textContent = "";
        for (var i = 0; i < 90; i++) {
            var piece = document.createElement("span");
            piece.className = "sprint-confetti-piece";
            piece.style.setProperty("--x", (Math.random() * 100).toFixed(1) + "%");
            piece.style.setProperty("--delay", (Math.random() * 0.9).toFixed(2) + "s");
            piece.style.setProperty("--duration", (2.6 + Math.random() * 1.6).toFixed(2) + "s");
            piece.style.setProperty("--drift", ((Math.random() - 0.5) * 14).toFixed(1) + "vw");
            piece.style.setProperty("--spin", Math.round((Math.random() - 0.5) * 720) + "deg");
            piece.style.backgroundColor = colors[i % colors.length];
            confettiContainer.appendChild(piece);
        }
        confettiContainer.hidden = false;
        window.clearTimeout(confettiTimer);
        confettiTimer = window.setTimeout(function () {
            confettiContainer.hidden = true;
            confettiContainer.textContent = "";
        }, 4600);
    }

    function showFinishBanner(car, nowSeconds) {
        var position = standings().indexOf(car) + 1;
        finishBanner.textContent = position === 1 ? "🏆 You Win!" :
            "Finished " + ordinal(position) + " of " + cars.length;
        finishBanner.hidden = false;
        finishBannerHideAt = nowSeconds + 3;
        if (position === 1) { launchConfetti(); }
    }

    function clearFinishBanner() {
        finishBanner.hidden = true;
        finishBannerHideAt = 0;
        window.clearTimeout(confettiTimer);
        confettiContainer.hidden = true;
        confettiContainer.textContent = "";
    }

    function setMode(nextMode) {
        if (isMobileDevice && nextMode === "race") { return; }
        mode = nextMode === "demo" ? "demo" : "race";
        document.documentElement.dataset.gameMode = mode;
        document.getElementById("sprint-mode-race").setAttribute("aria-pressed", String(mode === "race"));
        document.getElementById("sprint-mode-demo").setAttribute("aria-pressed", String(mode === "demo"));
    }

    function trackById(id) {
        for (var i = 0; i < TRACKS.length; i++) {
            if (TRACKS[i].id === id) { return TRACKS[i]; }
        }
        return null;
    }

    /* Back to the start menu (track / mode selection) without starting a
       race. The last race stays over; the player picks again first. */
    function showMenu() {
        gameState = "menu";
        keys.up = keys.down = keys.left = keys.right = false;
        showBanner("");
        lapBanner.hidden = true;
        lapBannerHideAt = 0;
        clearFinishBanner();
        goHideAt = 0;
        pausedFrom = null;
        resultsOverlay.hidden = true;
        pauseOverlay.hidden = true;
        hud.hidden = true;
        menuOverlay.hidden = false;
        var a = audio();
        if (a) {
            a.stopEngine();
            a.stopCrowd();
        }
    }

    /* Mini-map of one circuit, drawn from its own centreline geometry so
       the thumbnail always matches the track it selects (including the
       bridge circuit, whose elevated straight is just another run here). */
    function drawTrackThumbnail(canvasEl, def) {
        var segments = buildTrackSegments(def);
        var length = 0;
        for (var s = 0; s < segments.length; s++) {
            segments[s].start = length;
            length += segments[s].length;
        }
        function localPoint(distance) {
            var d = ((distance % length) + length) % length;
            for (var i = 0; i < segments.length; i++) {
                var seg = segments[i];
                if (d < seg.start + seg.length || i === segments.length - 1) {
                    var local = d - seg.start;
                    if (seg.kind === "straight") {
                        return { x: seg.x + Math.cos(seg.angle) * local, y: seg.y + Math.sin(seg.angle) * local };
                    }
                    var phi = seg.phi + seg.sign * local / seg.r;
                    return { x: seg.cx + seg.r * Math.cos(phi), y: seg.cy + seg.r * Math.sin(phi) };
                }
            }
            return { x: segments[0].x, y: segments[0].y };
        }
        var g = canvasEl.getContext("2d");
        var width = canvasEl.width;
        var height = canvasEl.height;
        var pad = 12;
        var scale = Math.min((width - pad * 2) / WORLD_W, (height - pad * 2) / WORLD_H);
        var ox = (width - WORLD_W * scale) / 2;
        var oy = (height - WORLD_H * scale) / 2;
        g.fillStyle = "#2e6b34";
        g.fillRect(0, 0, width, height);
        g.lineJoin = "round";
        g.lineCap = "round";
        var steps = 360;
        for (var pass = 0; pass < 3; pass++) {
            g.beginPath();
            for (var i = 0; i <= steps; i++) {
                var p = localPoint((i / steps) * length);
                var px = ox + p.x * scale;
                var py = oy + p.y * scale;
                if (i === 0) { g.moveTo(px, py); } else { g.lineTo(px, py); }
            }
            g.closePath();
            if (pass === 0) { g.strokeStyle = "#b3a68f"; g.lineWidth = (ROAD_HALF_WIDTH * 2 + 26) * scale; }
            else if (pass === 1) { g.strokeStyle = "#2f333a"; g.lineWidth = ROAD_HALF_WIDTH * 2 * scale; }
            else { g.strokeStyle = "#f4f8fc"; g.lineWidth = Math.max(1, 3 * scale); g.setLineDash([6, 6]); }
            g.stroke();
            g.setLineDash([]);
        }
    }

    function buildTrackPicker() {
        var picker = document.getElementById("sprint-track-picker");
        for (var i = 0; i < TRACKS.length; i++) {
            (function (def) {
                var button = document.createElement("button");
                button.type = "button";
                button.className = "sprint-track-option";
                button.dataset.trackId = def.id;
                button.setAttribute("aria-pressed", String(def === currentTrack));
                button.setAttribute("aria-label", def.name);
                var thumb = document.createElement("canvas");
                thumb.className = "sprint-track-thumb";
                thumb.width = 320;
                thumb.height = 200;
                thumb.setAttribute("aria-hidden", "true");
                drawTrackThumbnail(thumb, def);
                button.appendChild(thumb);
                var label = document.createElement("span");
                label.className = "sprint-track-name";
                label.textContent = def.name;
                button.appendChild(label);
                button.addEventListener("click", function () { selectTrack(def); });
                picker.appendChild(button);
            })(TRACKS[i]);
        }
    }

    function selectTrack(def) {
        if (!def) { return; }
        if (def !== currentTrack) {
            buildTrack(def);
            resetCars();
        }
        var options = document.querySelectorAll(".sprint-track-option");
        options.forEach(function (option) {
            option.setAttribute("aria-pressed", String(option.dataset.trackId === def.id));
        });
    }

    function startRace() {
        assignDriverNames();
        resetCars();
        raceTime = 0;
        standingsTimer = 0;
        menuOverlay.hidden = true;
        pauseOverlay.hidden = true;
        resultsOverlay.hidden = true;
        hud.hidden = false;
        hudStandings.textContent = "";
        lapBanner.hidden = true;
        lapBannerHideAt = 0;
        clearFinishBanner();
        goHideAt = 0;
        pausedFrom = null;
        countdownEndsAt = performance.now() + 3000;
        gameState = "countdown";
        wasPlayerFirst = false;
        /* The Start click / Enter key is a user gesture, so the audio
           context can be created here; idle engine during the countdown. */
        var a = audio();
        if (a) {
            a.ensure();
            a.setMuted(soundMuted);
            a.setEngine(0, false);
        }
    }

    function pauseRace() {
        if (gameState !== "racing" && gameState !== "countdown") { return; }
        pausedFrom = gameState;
        pausedAt = performance.now();
        gameState = "paused";
        pauseOverlay.hidden = false;
        var a = audio();
        if (a) { a.pause(); }
    }

    function resumeRace() {
        if (gameState !== "paused") { return; }
        pauseOverlay.hidden = true;
        var a = audio();
        if (a) { a.resume(); }
        if (pausedFrom === "countdown") {
            /* Hold the countdown still while paused, then carry on from
               exactly where it stopped. */
            countdownEndsAt += performance.now() - pausedAt;
            gameState = "countdown";
        } else {
            gameState = "racing";
        }
        pausedFrom = null;
    }

    function finishRace() {
        gameState = "finished";
        showBanner("");
        var a = audio();
        if (a) {
            a.stopEngine();
            a.stopCrowd();
            a.cheer(mode === "demo" ? 0.7 : (standings()[0].def.isPlayer ? 1 : 0.6));
        }
        var finalOrder = standings();
        var winner = finalOrder[0];
        if (mode === "demo") {
            resultsSummary.textContent = winner.def.name + " wins the demo in " + formatTime(winner.finishTime) + ".";
        } else {
            var headline = winner.def.isPlayer && winner.def.name === "You"
                ? "You win!"
                : winner.def.name + " wins.";
            resultsSummary.textContent = headline + " Final time " + formatTime(winner.finishTime) + ".";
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
        if (mode === "race" && order.length > 0) {
            var playerFirst = order[0].def.isPlayer;
            if (playerFirst && !wasPlayerFirst) {
                var cheerAudio = audio();
                if (cheerAudio) { cheerAudio.cheer(0.6); }
            }
            wasPlayerFirst = playerFirst;
        }
    }
    function tick(now) {
        var dt = Math.min((now - lastFrameAt) / 1000, 0.05);
        lastFrameAt = now;
        if (gameState === "countdown") {
            var remaining = countdownEndsAt - now;
            if (remaining > 0) {
                var label = remaining > 2000 ? "3" : remaining > 1000 ? "2" : "1";
                if (label !== countdownShown) {
                    showBanner(label);
                    var pipAudio = audio();
                    if (pipAudio) { pipAudio.pip(false); }
                }
            } else {
                /* The race starts the instant GO! appears: input is
                   accepted from this frame, and the banner just lingers
                   briefly as feedback. */
                gameState = "racing";
                raceStartedAt = now;
                for (var i = 0; i < cars.length; i++) { cars[i].lapStartedAt = now; }
                showBanner("GO!");
                goHideAt = now + 700;
                var goAudio = audio();
                if (goAudio) {
                    goAudio.go();
                    goAudio.startCrowd();
                }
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
            for (var k = 0; k < cars.length; k++) { clampToTrack(cars[k]); }
            var engineAudio = audio();
            if (engineAudio) {
                var focusCar = mode === "demo" ? standings()[0] : cars[0];
                if (focusCar) {
                    var ratio = Math.abs(focusCar.speed) / focusCar.def.maxSpeed;
                    engineAudio.setEngine(ratio, ratio < 0.95);
                }
            }
            standingsTimer += dt;
            if (standingsTimer >= 0.2) {
                standingsTimer = 0;
                updateStandingsText();
            }
            if (lapBannerHideAt && nowSeconds >= lapBannerHideAt) {
                lapBanner.hidden = true;
                lapBannerHideAt = 0;
            }
            /* The race runs until the last car has crossed the line. */
            if (cars.every(function (car) { return car.finished; })) { finishRace(); }
        }
        if (goHideAt && now >= goHideAt) {
            goHideAt = 0;
            showBanner("");
        }
        if (finishBannerHideAt && now / 1000 >= finishBannerHideAt) {
            finishBanner.hidden = true;
            finishBannerHideAt = 0;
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
        } else if (key === "m" || key === "M") {
            toggleMute();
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
    var raceModeButton = document.getElementById("sprint-mode-race");
    if (isMobileDevice) {
        raceModeButton.disabled = true;
        raceModeButton.setAttribute("aria-disabled", "true");
        raceModeButton.textContent = "Race — needs a keyboard";
    }
    raceModeButton.addEventListener("click", function () { setMode("race"); });
    document.getElementById("sprint-mode-demo").addEventListener("click", function () { setMode("demo"); });
    document.getElementById("sprint-start").addEventListener("click", startRace);
    document.getElementById("sprint-resume").addEventListener("click", resumeRace);
    document.getElementById("sprint-restart").addEventListener("click", startRace);
    document.getElementById("sprint-race-again").addEventListener("click", showMenu);
    if (soundButton) {
        soundButton.addEventListener("click", toggleMute);
    }
    applyMute();

    var initialTrack = trackById(new URLSearchParams(window.location.search).get("track")) || TRACKS[0];
    buildTrackPicker();
    buildTrack(initialTrack);
    selectTrack(initialTrack);
    setMode(mode);
    resetCars();
    resize();
    lastFrameAt = performance.now();
    requestAnimationFrame(tick);
})();
