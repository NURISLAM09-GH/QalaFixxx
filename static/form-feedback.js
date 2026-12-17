document.querySelectorAll("#report-draft textarea, input[type=file]").forEach((field) => {
    field.addEventListener("input", () => {
        if (field.type === "file") {
            const file = field.files[0];
            field.setCustomValidity(file && file.size > 5 * 1024 * 1024
                ? "Көлемі 5 МБ-тан аспайтын фото таңдаңыз." : "");
        } else {
            field.setCustomValidity(field.value && !field.value.trim()
                ? "Сипаттаманы мәтінмен толтырыңыз." : "");
        }
        field.reportValidity();
    });
});

document.querySelectorAll("[data-pending-label]").forEach((button) => {
    const originalLabel = button.textContent;
    button.form.addEventListener("submit", (event) => {
        if (event.defaultPrevented) return;
        button.disabled = true;
        button.textContent = button.dataset.pendingLabel;
    });
    window.addEventListener("pageshow", () => {
        button.disabled = false;
        button.textContent = originalLabel;
    });
});
