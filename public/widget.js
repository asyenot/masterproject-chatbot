(function () {
  "use strict";

  if (window.__masterProjectChatLoaded) return;
  window.__masterProjectChatLoaded = true;

  function findWidgetScript() {
    if (document.currentScript) return document.currentScript;
    var scripts = document.getElementsByTagName("script");
    for (var i = scripts.length - 1; i >= 0; i--) {
      if (scripts[i].src && scripts[i].src.indexOf("widget.js") !== -1) {
        return scripts[i];
      }
    }
    return null;
  }

  var scriptEl = findWidgetScript();
  var apiBase = window.location.origin;
  if (scriptEl) {
    if (scriptEl.dataset && scriptEl.dataset.apiBase) {
      apiBase = scriptEl.dataset.apiBase.replace(/\/+$/, "");
    } else if (scriptEl.src) {
      try {
        apiBase = new URL(scriptEl.src).origin;
      } catch (_err) {
        apiBase = window.location.origin;
      }
    }
  }

  var TITLE = (scriptEl && scriptEl.dataset && scriptEl.dataset.title) || "Master Project Assistant";
  var SUBTITLE = (scriptEl && scriptEl.dataset && scriptEl.dataset.subtitle) || "FKM UTM · masterproject.c23434.net";
  var GREETING =
    (scriptEl && scriptEl.dataset && scriptEl.dataset.greeting) ||
    "Hi! Ask me anything about the FKM Master Project portal: course code, supervisors, topics, assessment dates, logbook, templates, report and final submission. Boleh tanya dalam Bahasa Melayu juga.";
  var STORAGE_KEY = "mpc_chat_history_v1";

  var QUICK_QUESTIONS = [
    "How do I start my Master Project?",
    "What are the assessment components and dates?",
    "Where can I download the report templates?",
    "What do I need for final submission?"
  ];

  var history = [];
  try {
    var saved = sessionStorage.getItem(STORAGE_KEY);
    if (saved) {
      var parsed = JSON.parse(saved);
      if (Array.isArray(parsed)) history = parsed.slice(-10);
    }
  } catch (_err) {
    history = [];
  }

  function saveHistory() {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(history.slice(-10)));
    } catch (_err) {
      // Ignore storage quota errors in private browsing
    }
  }

  function appendFormattedText(container, text) {
    var lines = String(text || "").split(/\r?\n/);
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (!line.trim()) {
        if (i > 0 && i < lines.length - 1) {
          var spacer = document.createElement("div");
          spacer.style.height = "6px";
          container.appendChild(spacer);
        }
        continue;
      }
      var p = document.createElement("div");
      p.className = "mpc-line";
      // Safe inline rendering for **bold** and https:// links (with or without `backticks`)
      var tokenRegex = /(\*\*[^*]+\*\*|`https?:\/\/[^\s`]+`|https?:\/\/[^\s<>)"`]+)/g;
      var lastIdx = 0;
      var match;
      while ((match = tokenRegex.exec(line)) !== null) {
        if (match.index > lastIdx) {
          p.appendChild(document.createTextNode(line.slice(lastIdx, match.index)));
        }
        var token = match[0];
        if (token.indexOf("**") === 0 && token.lastIndexOf("**") === token.length - 2) {
          var strong = document.createElement("strong");
          strong.textContent = token.slice(2, -2);
          p.appendChild(strong);
        } else {
          token = token.replace(/`/g, "");
          var cleanUrl = token.replace(/[.,;!?]+$/, "");
          var trailing = token.slice(cleanUrl.length);
          var link = document.createElement("a");
          link.href = cleanUrl;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = cleanUrl;
          p.appendChild(link);
          if (trailing) p.appendChild(document.createTextNode(trailing));
        }
        lastIdx = tokenRegex.lastIndex;
      }
      if (lastIdx < line.length) {
        p.appendChild(document.createTextNode(line.slice(lastIdx)));
      }
      container.appendChild(p);
    }
  }

  function mountWidget() {
    var host = document.createElement("div");
    host.id = "mpc-chatbot-host";
    host.style.position = "fixed";
    host.style.zIndex = "2147483000";
    host.style.bottom = "20px";
    host.style.right = "20px";
    document.body.appendChild(host);

    var shadow = host.attachShadow({ mode: "open" });

    var style = document.createElement("style");
    style.textContent = [
      ":host { all: initial; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }",
      "* { box-sizing: border-box; }",
      ".mpc-fab {",
      "  width: 58px; height: 58px; border-radius: 999px; border: none; cursor: pointer;",
      "  background: linear-gradient(135deg, #7f1d1d 0%, #b91c1c 100%); color: #fff;",
      "  box-shadow: 0 10px 26px rgba(127, 29, 29, 0.35); display: flex;",
      "  align-items: center; justify-content: center; transition: transform 0.18s ease, box-shadow 0.18s ease;",
      "}",
      ".mpc-fab:hover { transform: translateY(-2px) scale(1.03); box-shadow: 0 14px 30px rgba(127, 29, 29, 0.42); }",
      ".mpc-panel {",
      "  position: fixed; bottom: 88px; right: 20px; width: 380px; max-width: calc(100vw - 24px);",
      "  height: 540px; max-height: calc(100vh - 110px); background: #ffffff; border-radius: 16px;",
      "  box-shadow: 0 20px 50px rgba(15, 23, 42, 0.22); border: 1px solid #e2e8f0;",
      "  display: none; flex-direction: column; overflow: hidden;",
      "}",
      ".mpc-panel.open { display: flex; }",
      ".mpc-header {",
      "  background: linear-gradient(135deg, #7f1d1d 0%, #991b1b 100%); color: #ffffff;",
      "  padding: 14px 16px; display: flex; align-items: center; justify-content: space-between; gap: 8px;",
      "}",
      ".mpc-title { font-size: 15px; font-weight: 700; line-height: 1.25; }",
      ".mpc-subtitle { font-size: 11px; opacity: 0.85; margin-top: 2px; }",
      ".mpc-header-actions { display: flex; gap: 6px; }",
      ".mpc-icon-btn {",
      "  background: rgba(255, 255, 255, 0.16); border: none; color: #fff; border-radius: 8px;",
      "  padding: 5px 8px; cursor: pointer; font-size: 12px; font-weight: 600;",
      "}",
      ".mpc-icon-btn:hover { background: rgba(255, 255, 255, 0.28); }",
      ".mpc-messages {",
      "  flex: 1; overflow-y: auto; padding: 14px; background: #f8fafc;",
      "  display: flex; flex-direction: column; gap: 10px;",
      "}",
      ".mpc-msg { max-width: 86%; padding: 10px 12px; border-radius: 12px; font-size: 13.5px; line-height: 1.48; word-wrap: break-word; }",
      ".mpc-msg.bot { align-self: flex-start; background: #ffffff; color: #0f172a; border: 1px solid #e2e8f0; border-bottom-left-radius: 4px; }",
      ".mpc-msg.user { align-self: flex-end; background: #991b1b; color: #ffffff; border-bottom-right-radius: 4px; }",
      ".mpc-msg a { color: #b91c1c; text-decoration: underline; }",
      ".mpc-msg.user a { color: #fecaca; }",
      ".mpc-line { margin: 2px 0; }",
      ".mpc-sources { margin-top: 8px; padding-top: 8px; border-top: 1px solid #f1f5f9; display: flex; flex-wrap: wrap; gap: 6px; }",
      ".mpc-source-pill {",
      "  font-size: 11px; background: #fef2f2; color: #991b1b; border: 1px solid #fecaca;",
      "  border-radius: 999px; padding: 3px 8px; text-decoration: none !important; max-width: 100%;",
      "  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;",
      "}",
      ".mpc-source-pill:hover { background: #fee2e2; }",
      ".mpc-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px; }",
      ".mpc-chip {",
      "  background: #ffffff; border: 1px solid #cbd5e1; color: #334155; border-radius: 999px;",
      "  padding: 5px 10px; font-size: 12px; cursor: pointer; text-align: left;",
      "}",
      ".mpc-chip:hover { border-color: #991b1b; color: #991b1b; background: #fef2f2; }",
      ".mpc-form {",
      "  padding: 10px; background: #ffffff; border-top: 1px solid #e2e8f0;",
      "  display: flex; gap: 8px; align-items: center;",
      "}",
      ".mpc-input {",
      "  flex: 1; border: 1px solid #cbd5e1; border-radius: 10px; padding: 9px 12px;",
      "  font-size: 13.5px; outline: none; font-family: inherit; color: #0f172a; background: #fff;",
      "}",
      ".mpc-input:focus { border-color: #991b1b; }",
      ".mpc-send {",
      "  background: #991b1b; color: #ffffff; border: none; border-radius: 10px;",
      "  padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;",
      "}",
      ".mpc-send:disabled { opacity: 0.55; cursor: not-allowed; }",
      ".mpc-typing { font-size: 12.5px; color: #64748b; font-style: italic; padding: 4px 2px; }",
      "@media (max-width: 480px) {",
      "  .mpc-panel { right: 12px; left: 12px; width: auto; bottom: 84px; }",
      "}"
    ].join("\n");

    var panel = document.createElement("div");
    panel.className = "mpc-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", TITLE);

    var header = document.createElement("div");
    header.className = "mpc-header";

    var headerLeft = document.createElement("div");
    var titleEl = document.createElement("div");
    titleEl.className = "mpc-title";
    titleEl.textContent = TITLE;
    var subEl = document.createElement("div");
    subEl.className = "mpc-subtitle";
    subEl.textContent = SUBTITLE;
    headerLeft.appendChild(titleEl);
    headerLeft.appendChild(subEl);

    var headerActions = document.createElement("div");
    headerActions.className = "mpc-header-actions";
    var clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "mpc-icon-btn";
    clearBtn.textContent = "Clear";
    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "mpc-icon-btn";
    closeBtn.textContent = "Close";
    headerActions.appendChild(clearBtn);
    headerActions.appendChild(closeBtn);

    header.appendChild(headerLeft);
    header.appendChild(headerActions);

    var messagesEl = document.createElement("div");
    messagesEl.className = "mpc-messages";

    var form = document.createElement("form");
    form.className = "mpc-form";
    var input = document.createElement("input");
    input.className = "mpc-input";
    input.type = "text";
    input.placeholder = "Ask about Master Project dates, templates...";
    input.maxLength = 1000;
    input.autocomplete = "off";

    var sendBtn = document.createElement("button");
    sendBtn.className = "mpc-send";
    sendBtn.type = "submit";
    sendBtn.textContent = "Send";

    form.appendChild(input);
    form.appendChild(sendBtn);

    panel.appendChild(header);
    panel.appendChild(messagesEl);
    panel.appendChild(form);

    var fab = document.createElement("button");
    fab.type = "button";
    fab.className = "mpc-fab";
    fab.setAttribute("aria-label", "Open " + TITLE);
    fab.innerHTML =
      '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>';

    shadow.appendChild(style);
    shadow.appendChild(panel);
    shadow.appendChild(fab);

    function scrollBottom() {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function addMessageBubble(role, text, sources) {
      var bubble = document.createElement("div");
      bubble.className = "mpc-msg " + (role === "user" ? "user" : "bot");
      appendFormattedText(bubble, text);

      if (role !== "user" && Array.isArray(sources) && sources.length > 0) {
        var srcWrap = document.createElement("div");
        srcWrap.className = "mpc-sources";
        for (var i = 0; i < sources.length; i++) {
          var src = sources[i];
          if (!src || !src.url) continue;
          var pill = document.createElement("a");
          pill.className = "mpc-source-pill";
          pill.href = src.url;
          pill.target = "_blank";
          pill.rel = "noopener noreferrer";
          pill.textContent = src.title || "Portal Source";
          pill.title = src.url;
          srcWrap.appendChild(pill);
        }
        if (srcWrap.children.length > 0) bubble.appendChild(srcWrap);
      }

      messagesEl.appendChild(bubble);
      scrollBottom();
      return bubble;
    }

    function renderInitialMessages() {
      messagesEl.innerHTML = "";
      addMessageBubble("bot", GREETING);

      if (history.length === 0) {
        var chips = document.createElement("div");
        chips.className = "mpc-chips";
        for (var i = 0; i < QUICK_QUESTIONS.length; i++) {
          (function (question) {
            var chip = document.createElement("button");
            chip.type = "button";
            chip.className = "mpc-chip";
            chip.textContent = question;
            chip.addEventListener("click", function () {
              sendQuestion(question);
            });
            chips.appendChild(chip);
          })(QUICK_QUESTIONS[i]);
        }
        messagesEl.appendChild(chips);
      } else {
        for (var j = 0; j < history.length; j++) {
          addMessageBubble(history[j].role === "user" ? "user" : "bot", history[j].content, history[j].sources);
        }
      }
      scrollBottom();
    }

    var isSending = false;

    async function sendQuestion(rawText) {
      var question = (rawText || "").trim();
      if (!question || isSending) return;

      isSending = true;
      sendBtn.disabled = true;
      input.value = "";

      addMessageBubble("user", question);
      var typingEl = document.createElement("div");
      typingEl.className = "mpc-typing";
      typingEl.textContent = "Searching Master Project portal...";
      messagesEl.appendChild(typingEl);
      scrollBottom();

      var payloadHistory = history.slice(-6).map(function (item) {
        return { role: item.role, content: item.content };
      });

      try {
        var res = await fetch(apiBase + "/api/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: question, history: payloadHistory })
        });
        var data = await res.json();
        if (typingEl.parentNode) typingEl.parentNode.removeChild(typingEl);

        if (!res.ok) {
          var errMsg = (data && data.detail) || "Sorry, something went wrong. Please try again.";
          addMessageBubble("bot", errMsg);
        } else {
          var answer = data.answer || "No response received.";
          var sources = data.sources || [];
          addMessageBubble("bot", answer, sources);
          history.push({ role: "user", content: question });
          history.push({ role: "assistant", content: answer, sources: sources });
          saveHistory();
        }
      } catch (_err) {
        if (typingEl.parentNode) typingEl.parentNode.removeChild(typingEl);
        addMessageBubble("bot", "Network error reaching the chatbot server. Please try again.");
      } finally {
        isSending = false;
        sendBtn.disabled = false;
        input.focus();
      }
    }

    fab.addEventListener("click", function () {
      var isOpen = panel.classList.toggle("open");
      if (isOpen) {
        setTimeout(function () {
          input.focus();
          scrollBottom();
        }, 40);
      }
    });

    closeBtn.addEventListener("click", function () {
      panel.classList.remove("open");
    });

    clearBtn.addEventListener("click", function () {
      history = [];
      saveHistory();
      renderInitialMessages();
    });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      sendQuestion(input.value);
    });

    renderInitialMessages();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountWidget);
  } else {
    mountWidget();
  }
})();
