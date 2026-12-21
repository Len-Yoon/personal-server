(() => {
    const maxEntries = 100;
    const validId = value => /^[1-9][0-9]{0,18}$/.test(value) && BigInt(value) <= 9223372036854775807n;

    function readIds(name) {
        const raw = document.cookie.split(";").map(part => part.trim())
            .find(part => part.startsWith(name + "="))?.slice(name.length + 1) || "";
        const entries = raw.split(".");
        if (raw.length > 2000 || entries.length > maxEntries) return [];
        return [...new Set(entries.filter(validId))];
    }

    const reset = document.querySelector("[data-library-reset]");
    if (reset) {
        reset.addEventListener("click", () => {
            if (!confirm("이 브라우저의 즐겨찾기와 상단 고정 설정을 초기화할까요? 저장한 책이나 영상, 메모는 유지됩니다.")) return;
            const prefix = reset.dataset.libraryReset;
            const message = document.querySelector("[data-library-message]");
            try {
                const secure = location.protocol === "https:" ? "; Secure" : "";
                for (const preference of ["favorites", "pins"]) {
                    const name = prefix + "_library_" + preference;
                    document.cookie = name + "=; Path=/; Max-Age=0; SameSite=Lax" + secure;
                    if (readIds(name).length) throw new Error("reset failed");
                }
                const destination = new URL(location.href);
                destination.searchParams.delete("page");
                destination.searchParams.delete("favorites");
                location.assign(destination.href);
            } catch {
                message.textContent = "브라우저 환경설정을 초기화할 수 없습니다.";
            }
        });
    }

    document.querySelectorAll("[data-library-preference]").forEach(button => {
        button.addEventListener("click", () => {
            const id = button.closest("[data-library-id]").dataset.libraryId;
            const prefix = button.closest("[data-library-prefix]").dataset.libraryPrefix;
            const name = prefix + "_library_" + button.dataset.libraryPreference;
            const message = document.querySelector("[data-library-message]");
            try {
                if (!validId(id)) return;
                const current = readIds(name);
                const updated = current.includes(id) ? current.filter(value => value !== id) : [...current, id];
                if (updated.length > maxEntries) {
                    message.textContent = "브라우저 환경설정은 항목당 최대 100개까지 저장할 수 있습니다.";
                    return;
                }
                const secure = location.protocol === "https:" ? "; Secure" : "";
                document.cookie = name + "=" + updated.join(".") + "; Path=/; Max-Age=31536000; SameSite=Lax" + secure;
                if (readIds(name).join(".") !== updated.join(".")) {
                    message.textContent = "브라우저 환경설정을 저장할 수 없습니다. 쿠키 허용 상태를 확인해 주세요.";
                    return;
                }
                const destination = new URL(location.href);
                destination.searchParams.delete("page");
                location.assign(destination.href);
            } catch {
                message.textContent = "브라우저 환경설정을 저장할 수 없습니다.";
            }
        });
    });
})();
