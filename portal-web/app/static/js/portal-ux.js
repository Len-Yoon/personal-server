/* Shared UI helpers. Server-side authentication and storage policies remain authoritative. */
(function (root) {
    "use strict";
    function uploadError(status, detail) {
        const messages = {
            401: "파일함 인증이 만료되었습니다. 다시 인증해주세요.",
            403: "파일함 접근 권한을 확인해주세요.",
            409: "이미 같은 이름의 파일이 있습니다.",
            413: "업로드 용량 제한을 초과했습니다.",
            422: "업로드할 파일과 대상 폴더를 확인해주세요.",
            429: "요청이 많습니다. 잠시 후 다시 시도해주세요.",
        };
        const allowed = ["파일 이름이 비어 있습니다.", "확장자가 없는 파일은 업로드할 수 없습니다.",
            "허용되지 않은 파일 형식입니다.", "보안 정책상 차단된 파일 형식입니다.",
            "숨김 이름은 사용할 수 없습니다.",
            "파일함 전체 용량 제한을 초과합니다. 불필요한 파일을 정리해주세요.",
            "디스크 여유 공간이 부족합니다. 파일 정리 후 다시 시도해주세요.",
            "저장 용량을 안전하게 확인할 수 없습니다.",
            "저장 공간을 안전하게 확인할 수 없습니다.", "허용되지 않는 경로입니다.",
            "심볼릭 링크 경로는 허용되지 않습니다.", "업로드할 폴더가 아닙니다.",
            "폴더를 찾을 수 없습니다."];
        if (status === 400 && typeof detail === "string") {
            if (allowed.includes(detail) || /^(파일은 \d+MB 이하만 업로드할 수 있습니다\.|한 번에 최대 \d+개 파일만 업로드할 수 있습니다\.|일괄 업로드 파일의 합계는 \d+MB 이하만 허용됩니다\.)$/.test(detail)) {
                return detail;
            }
        }
        if (status === 409 && detail === "이 요청에 처음 선택한 파일과 폴더를 사용해주세요.") return detail;
        return messages[status] || (status === 400 ? "파일 이름·형식·대상 폴더를 확인해주세요." : "서버에서 업로드를 처리하지 못했습니다. 잠시 후 다시 시도해주세요.");
    }

    function createUploader(options) {
        let busy = false;
        let pending;
        const {dropZone, progress, status, feedback, input, button, retry} = options;
        const uncertain = "저장 여부를 확인하지 못했습니다. 저장 확인·재시도를 눌러주세요.";

        function setBusy(value) {
            busy = value;
            if (input) input.disabled = value;
            if (button) button.disabled = value;
            if (retry) retry.disabled = value;
            dropZone?.classList.toggle("uploading", value);
        }

        function finish(message, success = false, keep = false) {
            status.textContent = message;
            if (!keep) {
                pending = undefined;
                if (input) input.value = "";
            }
            if (retry) retry.hidden = !pending;
            setBusy(false);
            if (success) {
                progress.value = 100;
                root.location.reload();
            }
            return success;
        }

        async function check(batch, canResend) {
            const controller = new AbortController();
            const timer = root.setTimeout(() => controller.abort(), 10000);
            try {
                const response = await root.fetch("/files/uploads/" + encodeURIComponent(batch.id), {
                    cache: "no-store", redirect: "error", signal: controller.signal,
                    headers: {Accept: "application/json"},
                });
                if (response.status === 401 || response.status === 403) {
                    return finish(uploadError(response.status), false, true);
                }
                if (response.status === 400) {
                    return finish("업로드 요청이 만료됐습니다. 파일 목록을 확인해주세요.");
                }
                if (!response.ok || response.redirected) return finish(uncertain, false, true);
                const result = await response.json();
                switch (result.status) {
                    case "saved":
                        if (result.count === batch.files.length) return finish("업로드 및 저장 완료", true);
                        break;
                    case "pending":
                        return finish("저장 결과가 아직 확정되지 않았습니다. 잠시 후 다시 확인하거나 파일 목록을 확인해주세요.", false, true);
                    case "missing":
                    case "failed":
                        if (canResend) return send(batch);
                        return finish("저장이 확인되지 않았습니다. 저장 확인·재시도로 다시 보낼 수 있습니다.", false, true);
                }
            } catch (_) {
                // An unavailable or unexpected status response cannot confirm a write.
            } finally {
                root.clearTimeout(timer);
            }
            return finish(uncertain, false, true);
        }

        function send(batch) {
            progress.value = 0;
            status.textContent = "전송 준비 중…";
            const form = new FormData();
            form.append("path", batch.path);
            form.append("request_id", batch.id);
            batch.files.forEach(file => form.append("uploads", file));
            return new Promise(resolve => {
                const xhr = new XMLHttpRequest();
                xhr.open("POST", "/files/uploads");
                xhr.setRequestHeader("Accept", "application/json");
                xhr.timeout = 600000;
                xhr.upload.onprogress = event => {
                    if (event.lengthComputable && event.total > 0) {
                        const percent = Math.min(100, Math.floor(event.loaded / event.total * 100));
                        progress.value = percent;
                        status.textContent = percent === 100 ? "전송 완료 · 서버 저장 확인 중…" : `전송 중 ${percent}%`;
                    } else {
                        progress.removeAttribute("value");
                        status.textContent = "전송 중…";
                    }
                };
                xhr.onload = () => {
                    let payload;
                    try { payload = JSON.parse(xhr.responseText); } catch (_) { payload = {}; }
                    if (!payload || typeof payload !== "object") payload = {};
                    const destination = new URL(xhr.responseURL || "/files/uploads", root.location.href);
                    if (xhr.status === 200 && payload.uploaded === true && destination.origin === root.location.origin && destination.pathname === "/files/uploads") {
                        resolve(finish("업로드 및 저장 완료", true));
                    } else if (xhr.status === 0 || xhr.status >= 500) {
                        resolve(check(batch, false));
                    } else {
                        resolve(finish(uploadError(xhr.status, payload.detail)));
                    }
                };
                xhr.onerror = xhr.ontimeout = xhr.onabort = () => resolve(check(batch, false));
                try { xhr.send(form); } catch (_) { resolve(check(batch, false)); }
            });
        }

        retry?.addEventListener("click", () => {
            if (busy || !pending) return;
            setBusy(true);
            return check(pending, true);
        });
        return function uploadFiles(files, targetPath) {
            if (busy || !files.length) return Promise.resolve(false);
            const nonce = Array.from(root.crypto.getRandomValues(new Uint8Array(16)),
                value => value.toString(16).padStart(2, "0")).join("");
            pending = {id: Math.floor(Date.now() / 1000) + "-" + nonce, files: Array.from(files), path: targetPath};
            if (retry) retry.hidden = true;
            feedback.hidden = false;
            setBusy(true);
            return send(pending);
        };
    }

    function bindSearchRetries(doc) {
        doc.addEventListener("click", async event => {
            const button = event.target.closest("[data-search-retry]");
            if (!button || button.disabled) return;
            const group = button.closest("[data-search-source]");
            if (!group) return;
            button.disabled = true;
            const status = group.querySelector('[role="status"]');
            status.textContent = "이 서비스 다시 검색 중…";
            const controller = new AbortController();
            const timeout = root.setTimeout(() => controller.abort(), 10000);
            try {
                const query = new URLSearchParams({source: group.dataset.searchSource, q: group.dataset.searchQuery});
                const response = await root.fetch(`/search/retry?${query}`, {signal: controller.signal, headers: {Accept: "text/html"}});
                if (!response.ok || response.redirected || !(response.headers.get("Content-Type") || "").includes("text/html")) throw new Error("retry failed");
                const fragment = doc.createElement("template");
                fragment.innerHTML = await response.text();
                const replacement = fragment.content.firstElementChild;
                if (fragment.content.childElementCount !== 1 || !replacement?.matches("section.search-group") || replacement.dataset.searchSource !== group.dataset.searchSource) throw new Error("invalid retry response");
                group.replaceWith(replacement);
            } catch (_) {
                status.textContent = "응답을 확인하지 못했습니다. 다시 시도해주세요.";
                button.disabled = false;
            } finally {
                root.clearTimeout(timeout);
            }
        });
    }
    root.PortalUX = {createUploader, uploadError, bindSearchRetries};
    if (typeof module !== "undefined") module.exports = root.PortalUX;
})(typeof window !== "undefined" ? window : globalThis);
