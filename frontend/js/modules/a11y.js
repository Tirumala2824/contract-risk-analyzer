/**
 * Shared Accessibility (A11y) Utilities
 * Centralizes keyboard tablist navigation, focus transitions, and accessible tooltips.
 */

const tablistCleanups = new WeakMap();
const activeTooltips = new Set();
let escapeListenerBound = false;

/**
 * Resolve an element from either an HTMLElement reference or a CSS selector.
 * @param {HTMLElement|string|null} target
 * @returns {HTMLElement|null}
 */
function resolveElement(target) {
    if (!target) return null;
    if (typeof target === 'string') {
        return document.querySelector(target);
    }
    return target instanceof HTMLElement ? target : null;
}

/**
 * Synchronize active tab visual state, ARIA attributes, roving tabindex, and tabpanel labelling.
 * @param {HTMLElement|string} tablist
 * @param {HTMLElement|string} activeTab
 * @param {HTMLElement|string|null} [panel]
 */
export function setActiveTab(tablist, activeTab, panel = null) {
    const tablistEl = resolveElement(tablist);
    const activeTabEl = resolveElement(activeTab);
    if (!tablistEl || !activeTabEl) return;

    const tabs = Array.from(tablistEl.querySelectorAll('[role="tab"]'));
    tabs.forEach((tab) => {
        const isSelected = tab === activeTabEl;
        tab.classList.toggle('active', isSelected);
        tab.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        tab.tabIndex = isSelected ? 0 : -1;
    });

    const panelEl = resolveElement(panel) ||
        (activeTabEl.getAttribute('aria-controls')
            ? document.getElementById(activeTabEl.getAttribute('aria-controls'))
            : null);

    if (panelEl && activeTabEl.id) {
        panelEl.setAttribute('aria-labelledby', activeTabEl.id);
    }
}

/**
 * Initialize roving-tabindex keyboard navigation for a WAI-ARIA tablist.
 * Supports ArrowRight, ArrowLeft, Home, End for focus movement and Enter/Space for activation.
 *
 * @param {HTMLElement|string} tablist
 * @param {{ onActivate?: (tabEl: HTMLElement) => void }} [options]
 * @returns {() => void} cleanup function
 */
export function initTablist(tablist, { onActivate } = {}) {
    const tablistEl = resolveElement(tablist);
    if (!tablistEl) return () => {};

    // Clean up any previous listeners when re-rendering tabs
    const previousCleanup = tablistCleanups.get(tablistEl);
    if (previousCleanup) {
        previousCleanup();
    }

    if (!tablistEl.getAttribute('role')) {
        tablistEl.setAttribute('role', 'tablist');
    }

    const getTabs = () => Array.from(tablistEl.querySelectorAll('[role="tab"]:not([disabled])'));

    // Ensure at least one tab is tabbable
    const initialTabs = getTabs();
    if (initialTabs.length > 0 && !initialTabs.some((t) => t.tabIndex === 0)) {
        const selected = initialTabs.find((t) => t.getAttribute('aria-selected') === 'true') || initialTabs[0];
        initialTabs.forEach((t) => {
            t.tabIndex = t === selected ? 0 : -1;
        });
    }

    const focusTab = (tabs, targetIndex) => {
        const nextTab = tabs[targetIndex];
        if (!nextTab) return;
        tabs.forEach((t) => {
            t.tabIndex = t === nextTab ? 0 : -1;
        });
        nextTab.focus();
    };

    const handleKeyDown = (event) => {
        const tabs = getTabs();
        if (tabs.length === 0) return;

        const currentTab = event.target.closest('[role="tab"]');
        if (!currentTab || !tablistEl.contains(currentTab)) return;

        const currentIndex = tabs.indexOf(currentTab);
        if (currentIndex === -1) return;

        let nextIndex = null;
        switch (event.key) {
            case 'ArrowRight':
                nextIndex = (currentIndex + 1) % tabs.length;
                break;
            case 'ArrowLeft':
                nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
                break;
            case 'Home':
                nextIndex = 0;
                break;
            case 'End':
                nextIndex = tabs.length - 1;
                break;
            case 'Enter':
            case ' ':
                event.preventDefault();
                if (typeof onActivate === 'function') {
                    onActivate(currentTab);
                } else {
                    currentTab.click();
                }
                return;
            default:
                return;
        }

        event.preventDefault();
        focusTab(tabs, nextIndex);
    };

    // Restore roving tabindex to the currently selected tab when focus leaves the tablist
    const handleFocusOut = (event) => {
        if (event.relatedTarget && tablistEl.contains(event.relatedTarget)) {
            return;
        }
        const tabs = getTabs();
        if (tabs.length === 0) return;
        const selected = tabs.find((t) => t.getAttribute('aria-selected') === 'true') || tabs[0];
        tabs.forEach((t) => {
            t.tabIndex = t === selected ? 0 : -1;
        });
    };

    tablistEl.addEventListener('keydown', handleKeyDown);
    tablistEl.addEventListener('focusout', handleFocusOut);

    const cleanup = () => {
        tablistEl.removeEventListener('keydown', handleKeyDown);
        tablistEl.removeEventListener('focusout', handleFocusOut);
        tablistCleanups.delete(tablistEl);
    };

    tablistCleanups.set(tablistEl, cleanup);
    return cleanup;
}

/**
 * Safely move keyboard focus to a target element during UI state transitions.
 * Ensures non-natively focusable containers receive tabindex="-1" when needed.
 *
 * @param {HTMLElement|string|null} target
 * @param {{ preventScroll?: boolean }} [options]
 * @returns {boolean} true if focus moved to the target
 */
export function transitionFocus(target, { preventScroll = false } = {}) {
    const el = resolveElement(target);
    if (!el || el.classList.contains('d-none') || el.hidden) {
        return false;
    }

    const nativelyFocusable = /^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/.test(el.tagName);
    if (!nativelyFocusable && !el.hasAttribute('tabindex')) {
        el.setAttribute('tabindex', '-1');
    }

    if (typeof el.focus === 'function') {
        el.focus({ preventScroll });
        return document.activeElement === el;
    }
    return false;
}

/**
 * Bind a single global Escape key handler to dismiss any open accessible tooltips
 * without moving keyboard focus (WCAG 2.2 SC 1.4.13).
 */
function ensureEscapeListener() {
    if (escapeListenerBound) return;
    escapeListenerBound = true;

    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || activeTooltips.size === 0) return;

        for (const entry of Array.from(activeTooltips)) {
            if (entry.isVisible) {
                entry.dismissByEscape();
            }
        }
    });
}

/**
 * Initialize WCAG 2.2 SC 1.4.13 compliant Bootstrap 5 tooltips.
 * - Triggers on hover and keyboard focus (`trigger: 'hover focus'`)
 * - Remains visible when the pointer moves onto the tooltip body (Hoverable)
 * - Dismisses immediately on Escape without moving keyboard focus (Dismissible)
 * - Prevents duplicate screen reader announcements when `aria-label` matches the tooltip title
 *
 * @param {Document|HTMLElement} [root=document]
 * @returns {Array<object>} initialized Bootstrap Tooltip instances
 */
export function initAccessibleTooltips(root = document) {
    const Tooltip = window.bootstrap?.Tooltip;
    if (!Tooltip || !root) return [];

    ensureEscapeListener();

    const triggers = Array.from(root.querySelectorAll('[data-bs-toggle="tooltip"]'));
    const instances = [];

    triggers.forEach((el) => {
        // Dispose any previous instance to avoid duplicate listeners on re-render
        const existing = Tooltip.getInstance(el);
        if (existing) {
            existing.dispose();
        }

        const labelText = el.getAttribute('data-bs-title') || el.getAttribute('title') || '';
        if (labelText && !el.getAttribute('aria-label')) {
            el.setAttribute('aria-label', labelText);
        }

        const tooltip = new Tooltip(el, {
            trigger: 'hover focus',
            placement: el.getAttribute('data-bs-placement') || 'top',
            delay: { show: 50, hide: 150 },
            customClass: 'a11y-tooltip',
            container: 'body'
        });

        const state = {
            el,
            tooltip,
            isVisible: false,
            isHoveringTrigger: false,
            isHoveringTip: false,
            dismissedByEscape: false,
            boundTip: null,
            dismissByEscape() {
                this.dismissedByEscape = true;
                this.isHoveringTip = false;
                this.tooltip.hide();
                this.dismissedByEscape = false;
            }
        };

        const onTriggerMouseEnter = () => {
            state.isHoveringTrigger = true;
        };

        const onTriggerMouseLeave = () => {
            state.isHoveringTrigger = false;
        };

        const onTipMouseEnter = () => {
            state.isHoveringTip = true;
        };

        const onTipMouseLeave = () => {
            state.isHoveringTip = false;
            if (!state.isHoveringTrigger && document.activeElement !== el) {
                tooltip.hide();
            }
        };

        const bindTipHover = () => {
            const tipEl = tooltip.tip ||
                (el.getAttribute('aria-describedby')
                    ? document.getElementById(el.getAttribute('aria-describedby'))
                    : null);

            if (tipEl && state.boundTip !== tipEl) {
                if (state.boundTip) {
                    state.boundTip.removeEventListener('mouseenter', onTipMouseEnter);
                    state.boundTip.removeEventListener('mouseleave', onTipMouseLeave);
                }
                tipEl.addEventListener('mouseenter', onTipMouseEnter);
                tipEl.addEventListener('mouseleave', onTipMouseLeave);
                state.boundTip = tipEl;
            }

            // Avoid duplicate screen reader announcements when aria-label already matches tooltip text
            const ariaLabel = el.getAttribute('aria-label');
            if (ariaLabel && labelText && ariaLabel.trim() === labelText.trim()) {
                el.removeAttribute('aria-describedby');
            }
        };

        el.addEventListener('mouseenter', onTriggerMouseEnter);
        el.addEventListener('mouseleave', onTriggerMouseLeave);

        el.addEventListener('show.bs.tooltip', () => {
            state.isVisible = true;
            activeTooltips.add(state);
        });

        el.addEventListener('inserted.bs.tooltip', () => {
            state.isVisible = true;
            activeTooltips.add(state);
            bindTipHover();
        });

        el.addEventListener('shown.bs.tooltip', () => {
            state.isVisible = true;
            activeTooltips.add(state);
            bindTipHover();
        });

        el.addEventListener('hide.bs.tooltip', (event) => {
            if (state.isHoveringTip && !state.dismissedByEscape) {
                event.preventDefault();
            }
        });

        el.addEventListener('hidden.bs.tooltip', () => {
            state.isVisible = false;
            state.isHoveringTip = false;
            activeTooltips.delete(state);
        });

        instances.push(tooltip);
    });

    return instances;
}
