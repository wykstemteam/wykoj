import { aceLang, createEditor, bindToEditor, initEditorContentFromURL } from "./editor.js";
import { renderMath, copyTextToClipboard } from "./utils.js";
import "./mobilemenu.js";
import "./search.js";

const isTyping = (e) => {
    const t = e.target || {};
    const tag = (t.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!t.isContentEditable;
};

$(() => {
    $(".render-math").each((i, e) => renderMath(e));
    $("[data-bs-toggle='tooltip']").tooltip();  // Enable tooltips globally

    // Leave confirmation dialog if there is modified input excluding search bar
    if ($(":input").length) {
        let askConfirm = false;
        $(":input").change((e) => {
            if ($(e.target).hasClass("search-query")) {
                return;
            }
            askConfirm = true;
        });
        $("form").submit(() => {
            askConfirm = false;
        });
        window.onbeforeunload = () => (askConfirm ? true : null);
    }

    // Copy sample test cases to clipboard
    if ($(".sample-io").length) {
        $(".sample-io").click(e => copyTextToClipboard(e.target));
    }

    // Sort tasks table by solves: none -> ascending -> descending -> none
    if ($(".sort-solves").length) {
        const nextSortState = { none: "asc", asc: "desc", desc: "none" };
        const sortIcon = { none: "fa-sort", asc: "fa-sort-up", desc: "fa-sort-down" };

        $(".sort-solves").click(function () {
            const $button = $(this);
            const $table = $button.closest("table");
            const $tbody = $table.find("tbody");
            const nextState = nextSortState[$button.data("sort")];
            $button.data("sort", nextState);
            $button.find("i").attr("class", `fas ${sortIcon[nextState]}`);

            const $rows = $tbody.find("tr").get();
            if (nextState === "none") {
                $rows.sort((a, b) => $(a).data("orig-index") - $(b).data("orig-index"));
            } else {
                $rows.sort((a, b) => {
                    const diff = $(a).data("solves") - $(b).data("solves");
                    return nextState === "asc" ? diff : -diff;
                });
            }
            $.each($rows, (i, row) => $tbody.append(row));
        });
    }

    // Floating back-to-top button
    const $backToTop = $("#back-to-top");
    if ($backToTop.length) {
        const toggleBackToTop = () => $backToTop.toggleClass("show", window.scrollY > 400);
        $(window).on("scroll", toggleBackToTop);
        toggleBackToTop();
        $backToTop.on("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
    }

    // Ctrl/Cmd+Enter submits the form being filled in (e.g. the submit page).
    document.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey)) return;
        if (!isTyping(e)) return;
        const form = e.target && e.target.form ? e.target.form : $("form")[0];
        if (!form) return;
        e.preventDefault();
        const submitButton = form.querySelector('[type="submit"]');
        if (submitButton) {
            submitButton.click();
        } else {
            $(form).trigger("submit");
        }
    });

    // Code editors
    if (location.pathname.match(/\/task\/[\w\d]+\/submit$/) && $("#editor").length) {
        const taskId = location.pathname.match(/\/task\/([\w\d]+)\/submit$/)[1];
        const draftKey = `wykoj:draft:${taskId}`;
        const langKey = `wykoj:language:${taskId}`;

        // Remember the language last used for this task.
        try {
            const savedLang = localStorage.getItem(langKey);
            if (savedLang) {
                const $opt = $("#language option").filter((i, o) => $(o).text() === savedLang);
                if ($opt.length) {
                    $("#language").val($opt.val());
                }
            }
        } catch (e) { /* localStorage unavailable */ }

        const language = $("#language > option:selected").text();
        const editor = createEditor("editor", aceLang[language], { minLines: 15, maxLines: 25 });
        bindToEditor(editor, $("#source_code"), null);

        $("#language").change(() => {
            const language = $("#language > option:selected").text();
            editor.setOption("mode", `ace/mode/${aceLang[language]}`);
            try { localStorage.setItem(langKey, language); } catch (e) { /* ignore */ }
        });

        // Restore an unsent draft (e.g. after an accidental reload/back).
        try {
            const raw = localStorage.getItem(draftKey);
            if (raw && !$("#source_code").val()) {
                const draft = JSON.parse(raw);
                if (draft && draft.code) {
                    editor.setValue(draft.code, -1);
                    if (draft.language) {
                        const $opt = $("#language option").filter((i, o) => $(o).text() === draft.language);
                        if ($opt.length) {
                            $("#language").val($opt.val());
                            editor.setOption("mode", `ace/mode/${aceLang[draft.language]}`);
                        }
                    }
                    $("#draft-notice").show();
                }
            }
        } catch (e) { /* corrupt draft - ignore */ }

        // Autosave the draft to localStorage while typing (debounced).
        let draftTimer = null;
        editor.session.on("change", () => {
            clearTimeout(draftTimer);
            draftTimer = setTimeout(() => {
                try {
                    localStorage.setItem(draftKey, JSON.stringify({
                        code: editor.getValue(),
                        language: $("#language > option:selected").text(),
                        savedAt: Date.now()
                    }));
                } catch (e) { /* ignore */ }
            }, 600);
        });

        // The draft is only kept until the form is submitted.
        $(editor.container).closest("form").on("submit", () => {
            try { localStorage.removeItem(draftKey); } catch (e) { /* ignore */ }
        });

        $("#discard-draft").on("click", () => {
            editor.setValue("", -1);
            $("#draft-notice").hide();
            try { localStorage.removeItem(draftKey); } catch (e) { /* ignore */ }
        });
    } else if (location.pathname.match(/\/submission\/\d+$/) && $("#editor").length) {
        const language = $("#lang").text();
        const editor = createEditor("editor", aceLang[language], { minLines: 15, maxLines: Infinity });
    } else if (location.pathname === "/admin/sidebar") {
        const editor = createEditor("editor", "html");
        bindToEditor(editor, $("#content"), $(".sidebar-preview"));
    } else if (location.pathname.match(/\/admin\/task\/[\w\d]+$/) && $("#editor").length) {
        const editor = createEditor("editor", "html", { minLines: 15, maxLines: 20 });
        bindToEditor(editor, $("#content"), $(".content-preview"));
    } else if (location.pathname.match(/\/admin\/contest\/\d+$/) && $("#editor").length) {
        const editor = createEditor("editor", "html", { minLines: 15, maxLines: 20 });
        bindToEditor(editor, $("#editorial_content"), $(".content-preview"));
    } else if (location.pathname === "/admin/guide") {
        const graderEditor = createEditor("editor-grader", "python", { maxLines: Infinity, readOnly: true });
        initEditorContentFromURL(graderEditor, "/static/editor/grader.py");

        const configEditor = createEditor("editor-config", "json", { maxLines: Infinity, readOnly: true });
        initEditorContentFromURL(configEditor, "/static/editor/config.json");

        const interactiveEditor = createEditor("editor-interactive", "c_cpp", { maxLines: Infinity, readOnly: true });
        initEditorContentFromURL(interactiveEditor, "/static/editor/interactive_grader.cpp");
    }
});