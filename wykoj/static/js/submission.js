// Refresh pending submission page + handy actions (copy source, shortcuts)

import { reloadPage } from "./utils.js";

$(() => {
    const submissionID = (location.pathname.match(/\/submission\/(\d+)/) || [])[1];

    // Live judging progress over Server-Sent Events (polling fallback).
    if (submissionID && $("#result").text() === "Pending") {
        const progressBar = document.getElementById("judge-progress-bar");
        const progressText = document.getElementById("judge-progress-text");

        const applyProgress = (progress) => {
            if (!progress) return;
            const done = Number(progress.done) || 0;
            const total = Number(progress.total) || 0;
            const stage = progress.stage || "judging";
            if (total > 0) {
                const pct = Math.max(0, Math.min(100, Math.round((done / total) * 100)));
                if (progressBar) progressBar.style.width = `${pct}%`;
                if (progressText) progressText.textContent = `${stage}: ${done}/${total} test cases`;
            } else if (progressText) {
                progressText.textContent = `${stage}: ${done} test case(s)`;
            }
        };

        const startPolling = () => {
            async function updateVerdict() {
                let resp = await fetch(`/api/submission/${submissionID}`);
                let data = await resp.json();
                if (data.verdict !== "pe") {
                    reloadPage();
                    return;
                }
                // Stop polling once the submission is more than 5 minutes old
                if (Date.now() - data.timestamp * 1000 > 5 * 60 * 1000) {
                    return;
                }
                setTimeout(updateVerdict, 1000);
            }
            setTimeout(updateVerdict, 1000);
        };

        if (window.EventSource) {
            const source = new EventSource(`/submission/${submissionID}/events`);
            source.onmessage = (event) => {
                try {
                    const data = JSON.parse(event.data);
                    applyProgress(data.progress);
                    if (data.verdict && data.verdict !== "pe") {
                        source.close();
                        reloadPage();
                    }
                } catch (err) { /* ignore malformed event */ }
            };
            source.onerror = () => {
                if (source.readyState === EventSource.CLOSED) {
                    startPolling();
                }
            };
            window.addEventListener("beforeunload", () => source.close());
        } else {
            startPolling();
        }
    }

    // Copy the whole source code to the clipboard.
    const editorEl = document.getElementById("editor");
    const getSource = () => {
        if (editorEl && window.ace) {
            return ace.edit(editorEl).getValue();
        }
        return editorEl ? editorEl.textContent : "";
    };

    const copySource = async () => {
        const text = getSource();
        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(text);
            } else {
                const ta = document.createElement("textarea");
                ta.value = text;
                ta.style.position = "fixed";
                ta.style.left = "-9999px";
                document.body.appendChild(ta);
                ta.select();
                document.execCommand("copy");
                ta.remove();
            }
            const $btn = $("#copy-source");
            const old = $btn.html();
            $btn.html('<i class="fas fa-check me-1"></i>Copied!');
            setTimeout(() => $btn.html(old), 1500);
        } catch (e) {
            // Clipboard unavailable - ignore.
        }
    };

    $("#copy-source").on("click", copySource);

    // Download the source code as a file with the right extension.
    const EXT = { "C": "c", "C++": "cpp", "Python": "py", "OCaml": "ml" };
    const downloadSource = () => {
        const language = ($("#lang").text() || "").trim();
        const ext = EXT[language] || "txt";
        const blob = new Blob([getSource()], { type: "text/plain;charset=utf-8" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `submission-${submissionID}.${ext}`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(a.href);
    };
    $("#download-source").on("click", downloadSource);

    // Keyboard shortcuts: S = source code, R = results, C = copy source.
    // Ignored while typing so they do not interfere with forms/editors.
    document.addEventListener("keydown", (e) => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        const t = e.target || {};
        const tag = (t.tagName || "").toUpperCase();
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || t.isContentEditable) return;

        const key = (e.key || "").toLowerCase();
        if (key === "s") {
            const target = document.getElementById("source-code");
            if (target) {
                e.preventDefault();
                target.scrollIntoView({ behavior: "smooth", block: "start" });
            }
        } else if (key === "r") {
            const target = document.getElementById("results");
            if (target) {
                e.preventDefault();
                target.scrollIntoView({ behavior: "smooth", block: "start" });
            }
        } else if (key === "c") {
            if ($("#copy-source").length) {
                e.preventDefault();
                copySource();
            }
        } else if (key === "d") {
            if ($("#download-source").length) {
                e.preventDefault();
                downloadSource();
            }
        }
    });
});
