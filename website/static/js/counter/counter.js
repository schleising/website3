(function () {
    "use strict";

    var STORAGE_KEY = "counter.value";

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

        function renderValue(announcement) {
            valueElement.textContent = String(currentValue);
            if (typeof announcement === "string") {
                statusElement.textContent = announcement;
            }
        }

        function spawnPlusOne() {
            var valueWrap = document.getElementById("counter-value-wrap");
            if (!(valueWrap instanceof HTMLElement)) {
                return;
            }

            var plusOne = document.createElement("span");
            plusOne.className = "counter-plus-one";
            plusOne.textContent = "+1";
            plusOne.setAttribute("aria-hidden", "true");
            valueWrap.appendChild(plusOne);

            var removed = false;
            function removePlusOne() {
                if (!removed) {
                    removed = true;
                    plusOne.remove();
                }
            }
            plusOne.addEventListener("animationend", removePlusOne, { once: true });
            // Fallback for reduced-motion / no-animationend environments.
            setTimeout(removePlusOne, 800);
        }

        function animateIncrement() {
            valueElement.classList.remove("counter-value--bump");
            // Force a reflow so rapid clicks restart the animation.
            void valueElement.offsetWidth;
            valueElement.classList.add("counter-value--bump");
            spawnPlusOne();
        }

        renderValue();

        incrementButton.addEventListener("click", function () {
            currentValue += 1;
            writeStoredValue(currentValue);
            renderValue("Count is now " + currentValue + ".");
            animateIncrement();
        });

        resetButton.addEventListener("click", function () {
            currentValue = 0;
            writeStoredValue(0);
            renderValue("Count reset to 0.");
        });
    }

    initializeCounter();
})();
