(() => {
    "use strict";
    let form;
    let feedback;
    let key;
    let saving = false;

    function values() {
        return {note: form.elements.note.value,
            tags: Array.from(form.querySelectorAll('input[name="tag"]:checked'), node => node.value),
            revision: form.elements.revision.value};
    }

    function remember() {
        try {
            sessionStorage.setItem(key, JSON.stringify(values()));
            return true;
        } catch {
            feedback.textContent = "초안을 보관할 수 없습니다. 메모를 복사해 보관한 뒤 다시 시도해주세요.";
            return false;
        }
    }

    function initialize(restoreDraft) {
        form = document.querySelector("#trade-review-form");
        feedback = document.querySelector("#review-feedback");
        if (!form || !feedback) return;
        key = "trade-review-draft:" + form.dataset.ticket;
        if (restoreDraft) {
            try {
                const raw = sessionStorage.getItem(key);
                const draft = raw ? JSON.parse(raw) : null;
                const allowed = Array.from(form.querySelectorAll('input[name="tag"]'), node => node.value);
                if (draft && typeof draft.note === "string" && draft.note.length <= 500
                    && /^(?:[0-9a-f]{32}|[0-9a-f]{64})$/.test(draft.revision) && Array.isArray(draft.tags)
                    && draft.tags.length <= allowed.length && new Set(draft.tags).size === draft.tags.length
                    && draft.tags.every(tag => allowed.includes(tag))) {
                    form.elements.note.value = draft.note;
                    form.elements.revision.value = draft.revision;
                    form.querySelectorAll('input[name="tag"]').forEach(node => {
                        node.checked = draft.tags.includes(node.value);
                    });
                    feedback.textContent = draft.tags.length > 2
                        ? "작성하던 초안을 복원했습니다. 복기 태그를 최대 2개로 줄인 뒤 저장해주세요."
                        : "이 탭에서 작성하던 초안을 복원했습니다. 내용을 확인하고 저장해주세요.";
                }
            } catch {
                feedback.textContent = "보관된 초안을 읽을 수 없습니다. 현재 내용을 확인해주세요.";
            }
        }
        form.addEventListener("input", remember);
        form.addEventListener("change", remember);
        const compare = document.querySelector("#review-use-current");
        if (compare) compare.addEventListener("click", () => {
            form.elements.revision.value = compare.dataset.revision;
            remember();
            feedback.textContent = "현재 저장 내용과 비교했습니다. 작성한 내용을 저장하려면 저장을 눌러주세요.";
            compare.disabled = true;
        });
        form.addEventListener("submit", submit);
    }

    async function submit(event) {
        event.preventDefault();
        if (saving || !remember()) return;
        const action = new URL(form.action, location.href);
        const login = new URL(form.dataset.login, location.href);
        if (action.origin !== location.origin || login.origin !== location.origin) return;
        const body = new URLSearchParams(new FormData(form));
        const controls = Array.from(form.elements);
        const disabled = controls.map(node => node.disabled);
        controls.forEach(node => { node.disabled = true; });
        saving = true;
        feedback.textContent = "복기를 저장하고 있습니다.";
        try {
            const response = await fetch(action.href, {method: "POST", body});
            const target = new URL(response.url || action.href);
            if (response.status === 401 || (response.redirected && target.pathname === "/auth/login")) {
                feedback.textContent = "초안을 보관했습니다. 다시 로그인해주세요.";
                location.assign(login.href);
                return;
            }
            if (target.origin !== location.origin) throw new Error("Unexpected response");
            if (response.ok && target.pathname === action.pathname && target.searchParams.get("saved") === "true") {
                try { sessionStorage.removeItem(key); } catch {}
                location.assign(target.href);
                return;
            }
            if (response.status === 400 || response.status === 409) {
                const documentCopy = new DOMParser().parseFromString(await response.text(), "text/html");
                const replacement = documentCopy.querySelector("main");
                if (!replacement?.querySelector("#trade-review-form")) throw new Error("Unexpected response");
                document.querySelector("main").replaceWith(document.importNode(replacement, true));
                initialize(false);
                remember();
                return;
            }
            feedback.textContent = "저장하지 못했습니다. 작성한 내용은 이 탭에 보관돼 있습니다. 다시 시도해주세요.";
        } catch {
            feedback.textContent = "연결을 확인한 뒤 다시 저장해주세요. 작성한 내용은 이 탭에 보관돼 있습니다.";
        } finally {
            controls.forEach((node, index) => { node.disabled = disabled[index]; });
            saving = false;
        }
    }

    initialize(true);
})();
