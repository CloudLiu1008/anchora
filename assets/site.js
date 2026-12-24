const zh = document.documentElement.lang.startsWith("zh");
const tabs = document.querySelectorAll("[data-panel]");
for (const tab of tabs)
  tab.addEventListener("click", () => {
    for (const item of tabs) {
      item.setAttribute("aria-pressed", String(item === tab));
      document.getElementById(item.dataset.panel).hidden = item !== tab;
    }
  });
for (const button of document.querySelectorAll("[data-copy]")) {
  button.addEventListener("click", async () => {
    const code = button.closest(".code").querySelector("code");
    try {
      await navigator.clipboard.writeText(code.innerText);
      button.textContent = zh ? "已复制" : "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      button.textContent = zh ? "已选中，请复制" : "Selected — copy now";
    }
    setTimeout(() => {
      button.textContent = zh ? "复制" : "Copy";
    }, 2200);
  });
}
