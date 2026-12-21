(function () {
    "use strict";

    var STORAGE_KEY = "counter.value";
    var ANIMATION_STORAGE_KEY = "counter.animation";
    var ANIMATIONS = ["pop", "pulse", "confetti"];

    function isAnimation(value) {
        return ANIMATIONS.indexOf(value) !== -1;
    }

    function readStoredAnimation() {
        try {
            var raw = window.localStorage.getItem(ANIMATION_STORAGE_KEY);
            if (isAnimation(raw)) {
                return raw;
            }
        } catch (error) {
            // Ignore storage read errors.
        }
        return null;
    }

    function writeStoredAnimation(animation) {
        try {
            window.localStorage.setItem(ANIMATION_STORAGE_KEY, animation);
        } catch (error) {
            // Ignore storage write errors; the in-memory choice still applies.
        }
    }

    function readStoredValue() {
        try {
            var raw = window.localStorage.getItem(STORAGE_KEY);
            if (typeof raw === "string" && /^\d+$/.test(raw)) {
                return parseInt(raw, 10);
            }
        } catch (error) {
            // Ignore storage read errors.
        }
        return null;
    }

    function writeStoredValue(value) {
        try {
            window.localStorage.setItem(STORAGE_KEY, String(value));
        } catch (error) {
            // Ignore storage write errors; the in-memory value still updates.
        }
    }

    function initializeCounter() {
        var valueElement = document.getElementById("counter-value");
        var incrementButton = document.getElementById("counter-increment");
        var resetButton = document.getElementById("counter-reset");
        var statusElement = document.getElementById("counter-status");
        var animationSelect = document.getElementById("counter-animation");

        if (
            !(valueElement instanceof HTMLElement) ||
            !(incrementButton instanceof HTMLElement) ||
            !(resetButton instanceof HTMLElement) ||
            !(statusElement instanceof HTMLElement)
        ) {
            return;
        }

        var storedValue = readStoredValue();
        if (storedValue === null) {
            storedValue = 0;
            writeStoredValue(0);
        }
        var currentValue = storedValue;

        var currentAnimation = readStoredAnimation();
        if (currentAnimation === null) {
            currentAnimation = "pop";
        }
        if (animationSelect instanceof HTMLSelectElement) {
            animationSelect.value = currentAnimation;
            animationSelect.addEventListener("change", function () {
                if (isAnimation(animationSelect.value)) {
                    currentAnimation = animationSelect.value;
                    writeStoredAnimation(currentAnimation);
                }
            });
        }

        function renderValue(announcement) {
            valueElement.textContent = String(currentValue);
            if (typeof announcement === "string") {
                statusElement.textContent = announcement;
            }
        }

        function removeAfterAnimation(element, fallbackMs) {
            var removed = false;
            function removeElement() {
                if (!removed) {
                    removed = true;
                    element.remove();
                }
            }
            element.addEventListener("animationend", removeElement, { once: true });
            // Fallback for reduced-motion / no-animationend environments.
            setTimeout(removeElement, fallbackMs);
        }

        function spawnPlusOne(variant) {
            var valueWrap = document.getElementById("counter-value-wrap");
            if (!(valueWrap instanceof HTMLElement)) {
                return;
            }

            var plusOne = document.createElement("span");
            plusOne.className = "counter-plus-one";
            if (variant === "rise") {
                plusOne.classList.add("counter-plus-one--rise");
            }
            plusOne.textContent = "+1";
            plusOne.setAttribute("aria-hidden", "true");
            valueWrap.appendChild(plusOne);
            removeAfterAnimation(plusOne, 800);
        }

        function spawnRings() {
            var valueWrap = document.getElementById("counter-value-wrap");
            if (!(valueWrap instanceof HTMLElement)) {
                return;
            }

            for (var i = 0; i < 2; i += 1) {
                var ring = document.createElement("span");
                ring.className = "counter-ring" + (i === 1 ? " counter-ring--delay" : "");
                ring.setAttribute("aria-hidden", "true");
                valueWrap.appendChild(ring);
                removeAfterAnimation(ring, 900);
            }
        }

        function spawnConfetti() {
            var valueWrap = document.getElementById("counter-value-wrap");
            if (!(valueWrap instanceof HTMLElement)) {
                return;
            }

            var colors = ["#2a5b90", "#4d7bb1", "#2f9a60", "#e0a32e", "#cb3e45", "#8b5cf6"];
            for (var i = 0; i < 12; i += 1) {
                var angle = Math.random() * Math.PI * 2;
                var distance = 2.2 + Math.random() * 2.0;
                var piece = document.createElement("span");
                piece.className = "counter-confetti";
                piece.setAttribute("aria-hidden", "true");
                piece.style.backgroundColor = colors[i % colors.length];
                piece.style.width = (0.35 + Math.random() * 0.25).toFixed(2) + "rem";
                piece.style.height = (0.35 + Math.random() * 0.25).toFixed(2) + "rem";
                piece.style.borderRadius = Math.random() > 0.5 ? "50%" : "0.15rem";
                piece.style.animationDelay = Math.floor(Math.random() * 60) + "ms";
                piece.style.setProperty("--burst-x", (Math.cos(angle) * distance).toFixed(2) + "rem");
                piece.style.setProperty("--burst-y", (Math.sin(angle) * distance - 0.8).toFixed(2) + "rem");
                piece.style.setProperty("--burst-rotation", Math.floor(Math.random() * 720 - 360) + "deg");
                valueWrap.appendChild(piece);
                removeAfterAnimation(piece, 1000);
            }
        }

        function animateIncrement(animation) {
            valueElement.classList.remove(
                "counter-value--bump",
                "counter-value--pulse",
                "counter-value--confetti"
            );
            // Force a reflow so rapid clicks restart the animation.
            void valueElement.offsetWidth;

            if (animation === "pulse") {
                valueElement.classList.add("counter-value--pulse");
                spawnRings();
                spawnPlusOne("rise");
            } else if (animation === "confetti") {
                valueElement.classList.add("counter-value--confetti");
                spawnConfetti();
            } else {
                valueElement.classList.add("counter-value--bump");
                spawnPlusOne();
            }
        }

        renderValue();

        incrementButton.addEventListener("click", function () {
            currentValue += 1;
            writeStoredValue(currentValue);
            renderValue("Count is now " + currentValue + ".");
            animateIncrement(currentAnimation);
        });

        resetButton.addEventListener("click", function () {
            currentValue = 0;
            writeStoredValue(0);
            renderValue("Count reset to 0.");
        });
    }

    initializeCounter();
})();
