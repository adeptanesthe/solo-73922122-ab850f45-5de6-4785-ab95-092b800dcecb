// 每个标签页各自保留最近一次成功试算的快照（sessionStorage），
// 结果里的单号固定来自该快照；草稿变化时只切换“当前 / 上次试算”标签。
(function () {
  "use strict";

  var STORAGE_KEY = "call-auction.trial-state.v1";
  var STATUS_CURRENT = "当前草稿与这份结果一致。";
  var STATUS_STALE =
    "这份结果对应上一次成功试算，当前草稿与它不一致，请重新试算。" +
    "成交表与余量表里的单号都是下方“本次试算的申报”中的原单号，不是当前表单的草稿序号。";

  var form = document.getElementById("trial-form");
  var container = document.getElementById("result-container");
  var hidden = document.getElementById("trial_state");
  var stateData = document.getElementById("trial-state-data");
  if (!form || !container || !hidden || !stateData) return;

  var table = form.querySelector(".entry-table");
  var statusTimer = null;
  var compareSeq = 0;

  var state = null;
  try {
    state = JSON.parse(stateData.textContent || "null");
  } catch (err) {
    state = null;
  }

  function readStoredState() {
    try {
      var raw = window.sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (err) {
      return null;
    }
  }

  function storeState(value) {
    try {
      window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    } catch (err) {
      /* 隐私模式下无法持久化；隐藏字段仍能保证本次提交可用。 */
    }
  }

  function useState(value) {
    state = value;
    hidden.value = value ? JSON.stringify(value) : "";
    if (value) storeState(value);
  }

  function forgetState() {
    state = null;
    hidden.value = "";
    try {
      window.sessionStorage.removeItem(STORAGE_KEY);
    } catch (err) {
      /* 无法访问存储时忽略。 */
    }
  }

  function setStatus(status) {
    var result = container.querySelector(".result");
    if (!result) return;
    result.setAttribute("data-status", status);
    var badge = result.querySelector('[data-role="result-status"]');
    if (badge) {
      badge.textContent = status === "current" ? "当前" : "上次试算";
      badge.classList.toggle("is-current", status === "current");
      badge.classList.toggle("is-stale", status !== "current");
    }
    var note = result.querySelector('[data-role="result-note"]');
    if (note) {
      note.textContent =
        status === "current" ? STATUS_CURRENT : STATUS_STALE;
    }
  }

  function showResult(html, status) {
    container.innerHTML = html;
    container.hidden = false;
    setStatus(status);
  }

  function clearResult() {
    container.innerHTML = "";
    container.hidden = true;
  }

  function renumber() {
    if (!table) return;
    var rows = Array.prototype.slice.call(table.querySelectorAll("tbody tr"));
    var next = 0;
    rows.forEach(function (row) {
      var fields = row.querySelectorAll("select, input");
      var blank = true;
      for (var i = 0; i < fields.length; i += 1) {
        if (fields[i].value.trim() !== "") {
          blank = false;
          break;
        }
      }
      var cell = row.querySelector(".order-no");
      if (blank) {
        row.classList.add("blank");
        if (cell) cell.textContent = "";
      } else {
        next += 1;
        row.classList.remove("blank");
        if (cell) cell.textContent = String(next);
      }
    });
  }

  function draftPayload() {
    var rows = [];
    if (table) {
      Array.prototype.forEach.call(
        table.querySelectorAll("tbody tr"),
        function (row) {
          var side = row.querySelector('select[name="side"]');
          var group = row.querySelector('input[name="account_group"]');
          var price = row.querySelector('input[name="price"]');
          var lots = row.querySelector('input[name="lots"]');
          rows.push({
            side: side ? side.value : "",
            account_group: group ? group.value : "",
            price: price ? price.value : "",
            lots: lots ? lots.value : "",
          });
        }
      );
    }
    var prev = form.querySelector('input[name="prev_close"]');
    return { prev_close: prev ? prev.value : "", rows: rows };
  }

  function postJson(url, payload) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      credentials: "same-origin"
    }).then(function (response) {
      return response.json().then(function (data) {
        return { ok: response.ok, data: data };
      });
    });
  }

  function refreshStatus() {
    if (!state) return;
    var seq = ++compareSeq;
    postJson("/api/compare", { state: state, draft: draftPayload() })
      .then(function (result) {
        if (seq !== compareSeq) return;
        if (!result.ok) {
          if (result.data && result.data.error) {
            // 快照本身失效：清掉，避免继续展示无法核对的结果。
            forgetState();
            clearResult();
          }
          return;
        }
        setStatus(result.data.status === "current" ? "current" : "stale");
      })
      .catch(function () {
        if (seq === compareSeq) setStatus("stale");
      });
  }

  function scheduleStatus() {
    if (statusTimer) window.clearTimeout(statusTimer);
    statusTimer = window.setTimeout(refreshStatus, 150);
  }

  function restoreFromTab() {
    var stored = readStoredState();
    if (!stored) {
      clearResult();
      return;
    }
    postJson("/api/restore", { state: stored, draft: draftPayload() })
      .then(function (result) {
        if (!result.ok || !result.data.html) {
          forgetState();
          clearResult();
          return;
        }
        useState(stored);
        showResult(
          result.data.html,
          result.data.status === "current" ? "current" : "stale"
        );
      })
      .catch(function () {
        // 网络失败时保留快照，下次加载再试。
        clearResult();
      });
  }

  // 服务端已经渲染结果（刚试算成功或校验退回）时，以服务端快照为准并存下。
  if (state) {
    storeState(state);
    hidden.value = JSON.stringify(state);
    refreshStatus();
  } else {
    restoreFromTab();
  }

  renumber();

  form.addEventListener("input", function () {
    renumber();
    scheduleStatus();
  });
  form.addEventListener("change", function () {
    renumber();
    scheduleStatus();
  });
})();
