"""Keyboard submission for transaction filters without native Enter support."""

import json

import streamlit.components.v1 as components


def submit_on_enter(fields, button):
    """Scope the listener to the containing query form or popover."""
    components.html("""<script>
    const [fields, button] = """ + json.dumps([fields, button]) + """;
    const panel = window.frameElement?.closest('[data-testid="stPopoverBody"], [data-testid="stForm"]');
    function submitOnEnter(event) {
        if (event.key !== "Enter" || event.repeat || event.isComposing || event.keyCode === 229
            || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
        const input = event.target;
        if (!input.matches('input') || !input.closest(fields)) return;
        const select = input.closest('[data-baseweb="select"]');
        // Let the native control commit its selection before previewing.
        window.setTimeout(() => {
            if (!panel.isConnected || !panel.getClientRects().length) return;
            if (select && (input.value || input.getAttribute("aria-expanded") === "true")) return;
            panel.querySelector(button)?.click();
        }, 0);
    }
    panel?.addEventListener("keydown", submitOnEnter, true);
    window.addEventListener("pagehide", () => panel?.removeEventListener("keydown", submitOnEnter, true));
    </script>""", height=0)
