const draftTools = document.querySelector("#report-draft-tools");
const draftForm = draftTools.closest("form");
const draftMessage = draftTools.querySelector("[data-draft-message]");
const draftKey = `qalafix:report-draft:${draftTools.dataset.account}`;
const draftFields = ["title", "category", "address", "description", "latitude", "longitude"];

function draftAction(selector, action) {
    draftTools.querySelector(selector).addEventListener("click", () => {
        try {
            draftMessage.textContent = action();
        } catch {
            draftMessage.textContent = "Нобаймен жұмыс істеу мүмкін болмады. Браузер параметрлерін тексеріңіз.";
        }
    });
}

draftAction("[data-draft-save]", () => {
    const values = Object.fromEntries(draftFields.map((name) => [name, draftForm.elements[name].value]));
    localStorage.setItem(draftKey, JSON.stringify(values));
    return "Нобай сақталды.";
});

draftAction("[data-draft-restore]", () => {
    const saved = localStorage.getItem(draftKey);
    if (!saved) return "Сақталған нобай жоқ.";
    const values = JSON.parse(saved);
    draftFields.forEach((name) => {
        if (typeof values[name] === "string") draftForm.elements[name].value = values[name];
    });
    draftForm.elements.description.setCustomValidity("");
    draftForm.elements.address.dispatchEvent(new Event("input", {bubbles: true}));
    showLocation();
    return "Нобай ашылды. Қажет болса, фотосын қайта таңдаңыз.";
});

draftAction("[data-draft-clear]", () => {
    localStorage.removeItem(draftKey);
    return "Сақталған нобай өшірілді.";
});

draftTools.hidden = false;
