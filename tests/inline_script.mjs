import assert from "node:assert/strict";

// Extract the first literal inline script from a trusted repository template.
export function inlineScript(template) {
    const opening = "<script>";
    const start = template.indexOf(opening);
    assert.notEqual(start, -1, "Missing inline script");
    const end = template.indexOf("</script>", start + opening.length);
    assert.notEqual(end, -1, "Unclosed inline script");
    return template.slice(start + opening.length, end);
}
