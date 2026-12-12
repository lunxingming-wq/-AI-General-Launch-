// Mobile browsers either resize the layout or pan a smaller visual viewport over it.
(() => {
    const root = document.documentElement;
    const view = document.currentScript.dataset.view;
    const viewport = window.visualViewport;
    const list = document.getElementById("chat-messages");
    root.dataset.qidongView = view;

    // Keep the last line visible when the message area shrinks, except while reading history.
    if (list && window.ResizeObserver) {
        let width = list.clientWidth, height = list.clientHeight;
        const nearEnd = () => list.scrollHeight - height - list.scrollTop <= 40;
        let atEnd = nearEnd(), measured = false;
        list.addEventListener("scroll", () => {
            if (width === list.clientWidth && height === list.clientHeight) atEnd = nearEnd();
        }, { passive: true });
        new ResizeObserver(() => {
            // The first notification can arrive after the reader has already scrolled.
            const changed = width !== list.clientWidth || height !== list.clientHeight;
            const follow = changed && (width === list.clientWidth || !measured ? nearEnd() : atEnd);
            measured = true;
            width = list.clientWidth;
            height = list.clientHeight;
            if (follow) list.scrollTop = list.scrollHeight;
            atEnd = nearEnd();
        }).observe(list);
    }

    const phone = matchMedia("(max-width: 767px), (any-pointer: coarse)");
    let frame = 0;
    function fit() {
        frame = 0;
        // Leave pinch-to-zoom and its pan gestures to the browser.
        if (viewport && (Math.abs(viewport.scale - 1) > 0.02 || viewport.height < 1)) return;
        const height = Math.round(viewport ? viewport.height : window.innerHeight);
        const top = Math.max(0, Math.round(viewport ? viewport.offsetTop : 0));
        const cover = Math.max(0, window.innerHeight - height - top);
        const style = root.style;
        if (style.getPropertyValue("--qd-height") === height + "px" &&
            style.getPropertyValue("--qd-top") === top + "px" &&
            style.getPropertyValue("--qd-cover") === cover + "px") return;

        const scroll = document.scrollingElement;
        const follow = view === "chat" && phone.matches && scroll && scroll.scrollTop > 0 &&
            scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop <= 40;
        style.setProperty("--qd-height", height + "px");
        style.setProperty("--qd-top", top + "px");
        style.setProperty("--qd-cover", cover + "px");
        root.toggleAttribute("data-qd-covered", cover > 1);
        root.toggleAttribute("data-qd-short", height < 320);
        if (follow) scroll.scrollTop = scroll.scrollHeight;
    }

    function schedule() {
        if (!frame) frame = requestAnimationFrame(fit);
    }
    viewport?.addEventListener("resize", schedule);
    viewport?.addEventListener("scroll", schedule);
    window.addEventListener("resize", schedule);
    window.addEventListener("pageshow", schedule);
    document.addEventListener("focusin", schedule);
    document.addEventListener("focusout", schedule);
    fit();
})();
