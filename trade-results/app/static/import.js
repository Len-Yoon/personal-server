const form = document.querySelector("#report-import");
const feedback = document.querySelector("#report-feedback");
form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = form.elements.reportFile.files[0];
    if (!file || file.size > 1024 * 1024) {
        feedback.textContent = "1 MiB 이하의 MT4 보고서를 선택해 주세요.";
        return;
    }
    const query = new URLSearchParams({currency: form.elements.currency.value, offset: form.elements.offset.value});
    const button = form.querySelector("button");
    button.disabled = true;
    feedback.textContent = "보고서를 확인하는 중입니다.";
    try {
        const response = await fetch("/reports?" + query, {method: "POST", body: file});
        if (!response.ok) {
            feedback.textContent = "가져오기에 실패했습니다. 보고서 형식·통화·브로커 시간대를 확인해 주세요.";
            return;
        }
        window.location.assign("/");
    } catch {
        feedback.textContent = "연결에 실패했습니다. 잠시 후 다시 시도해 주세요.";
    } finally {
        button.disabled = false;
    }
});
