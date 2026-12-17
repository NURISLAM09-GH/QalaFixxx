const form = document.querySelector("#report-draft");
const address = form.elements.address;
const category = form.elements.category;
const panel = document.querySelector("#similar-reports");
let timer;
let pending;

function checkAddress() {
    clearTimeout(timer);
    pending?.abort();
    panel.hidden = true;
    panel.replaceChildren();

    const text = address.value.trim();
    if (text.length < 4) return;
    const query = new URLSearchParams({ address: text, category: category.value });

    timer = setTimeout(async () => {
        const controller = new AbortController();
        pending = controller;
        try {
            const response = await fetch(`${form.dataset.similarUrl}?${query}`, {
                signal: controller.signal,
                headers: { Accept: "application/json" },
            });
            if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) return;
            const matches = await response.json();
            if (controller.signal.aborted || !matches.length) return;

            const heading = document.createElement("b");
            heading.textContent = "Осы мекенжайда ұқсас өтінім бар";
            const list = document.createElement("ul");
            for (const match of matches) {
                const item = document.createElement("li");
                const link = document.createElement("a");
                link.href = match.url;
                link.target = "_blank";
                link.rel = "noopener";
                link.textContent = match.title;
                item.append(link);
                list.append(item);
            }
            const note = document.createElement("p");
            note.textContent = "Өтінімді жаңа қойындыда ашып, «Мен де байқадым» деп белгілеңіз немесе жаңа өтінім жіберіңіз.";
            panel.append(heading, list, note);
            panel.hidden = false;
        } catch (error) {
            if (error.name !== "AbortError") console.warn("Ұқсас өтінімдерді жүктеу сәтсіз аяқталды.");
        }
    }, 350);
}

address.addEventListener("input", checkAddress);
category.addEventListener("change", checkAddress);
checkAddress();
