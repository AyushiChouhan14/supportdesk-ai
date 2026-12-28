/*
 * SupportDesk AI chat widget.
 *
 *   <script src="https://YOUR-SUPPORTDESK-HOST/widget.js"
 *           data-widget-key="YOUR_PUBLIC_WIDGET_KEY" async></script>
 *
 * Adds a chat button that opens the store's assistant in an iframe. The iframe only
 * renders on origins the store's admin has allowed (Content-Security-Policy
 * frame-ancestors). The widget key is public; it identifies the store, nothing more.
 */
;(function () {
  "use strict"

  var script = document.currentScript
  if (!script || window.__supportdeskWidget) return

  var key = script.getAttribute("data-widget-key") || ""
  if (!/^[A-Za-z0-9_-]{16,64}$/.test(key)) {
    console.warn("SupportDesk widget: missing or invalid data-widget-key")
    return
  }
  window.__supportdeskWidget = true

  var appOrigin = new URL(script.src, window.location.href).origin
  var label = script.getAttribute("data-label") || "Chat with us"
  var PLUM = "#6b2560"
  var FRAME_ID = "supportdesk-widget-frame"
  var CHAT_ICON =
    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/></svg>'
  var CLOSE_ICON =
    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>'

  function style(element, rules) {
    for (var name in rules) element.style.setProperty(name, rules[name])
  }

  var root = document.createElement("div")
  root.setAttribute("data-supportdesk-widget", "")
  style(root, {
    position: "fixed",
    right: "16px",
    bottom: "16px",
    "z-index": "2147483000",
    display: "flex",
    "flex-direction": "column",
    "align-items": "flex-end",
    gap: "12px",
  })

  var panel = document.createElement("div")
  panel.hidden = true
  style(panel, {
    width: "min(400px, calc(100vw - 32px))",
    height: "min(640px, calc(100vh - 104px))",
    "border-radius": "16px",
    overflow: "hidden",
    background: "#fff",
    "box-shadow": "0 12px 40px rgba(0, 0, 0, 0.18)",
  })

  var button = document.createElement("button")
  button.type = "button"
  button.setAttribute("aria-label", label)
  button.setAttribute("aria-expanded", "false")
  button.setAttribute("aria-controls", FRAME_ID)
  button.innerHTML = CHAT_ICON
  style(button, {
    width: "56px",
    height: "56px",
    "border-radius": "9999px",
    border: "0",
    padding: "0",
    cursor: "pointer",
    display: "inline-flex",
    "align-items": "center",
    "justify-content": "center",
    color: "#fff",
    background: PLUM,
    "box-shadow": "0 4px 16px rgba(0, 0, 0, 0.2)",
    outline: "none",
  })
  button.addEventListener("focus", function () {
    if (button.matches(":focus-visible")) {
      button.style.setProperty(
        "box-shadow",
        "0 0 0 3px #fff, 0 0 0 6px " + PLUM
      )
    }
  })
  button.addEventListener("blur", function () {
    button.style.setProperty("box-shadow", "0 4px 16px rgba(0, 0, 0, 0.2)")
  })

  var frame = null

  function open() {
    if (!frame) {
      frame = document.createElement("iframe")
      frame.id = FRAME_ID
      frame.title = "Customer support chat"
      frame.src = appOrigin + "/widget/" + encodeURIComponent(key)
      frame.setAttribute("referrerpolicy", "strict-origin-when-cross-origin")
      style(frame, {
        width: "100%",
        height: "100%",
        border: "0",
        display: "block",
      })
      panel.appendChild(frame)
    }
    panel.hidden = false
    button.setAttribute("aria-expanded", "true")
    button.setAttribute("aria-label", "Close chat")
    button.innerHTML = CLOSE_ICON
    frame.focus()
  }

  function close() {
    if (panel.hidden) return
    panel.hidden = true
    button.setAttribute("aria-expanded", "false")
    button.setAttribute("aria-label", label)
    button.innerHTML = CHAT_ICON
    button.focus()
  }

  button.addEventListener("click", function () {
    if (panel.hidden) open()
    else close()
  })

  // Escape inside the iframe arrives as a message; only our own frame is listened to.
  window.addEventListener("message", function (event) {
    if (
      !frame ||
      event.origin !== appOrigin ||
      event.source !== frame.contentWindow
    ) {
      return
    }
    if (event.data && event.data.type === "supportdesk:close") close()
  })
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") close()
  })

  root.appendChild(panel)
  root.appendChild(button)

  function mount() {
    document.body.appendChild(root)
  }
  if (document.body) mount()
  else document.addEventListener("DOMContentLoaded", mount)
})()
