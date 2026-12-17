if (navigator.clipboard?.writeText) {
    document.querySelectorAll("[data-copy-report-link]").forEach((button) => {
        const link = button.parentElement.querySelector("[data-report-link]");
        const status = button.parentElement.querySelector("[data-copy-status]");
        button.hidden = false;
        button.addEventListener("click", async () => {
            status.textContent = "";
            try {
                await navigator.clipboard.writeText(link.href);
                status.textContent = "Сілтеме көшірілді.";
            } catch {
                status.textContent = "Көшіру мүмкін болмады. Өтінім сілтемесін қолмен көшіріңіз.";
            }
        });
    });
}
