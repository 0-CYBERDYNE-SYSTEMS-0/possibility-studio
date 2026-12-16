(() => {
  "use strict";

  const MICROS = 1_000_000;
  const MAX_RATE_MICROS = 1_000_000_000_000;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function formatUsdMicros(micros) {
    if (micros === null || micros === undefined || !Number.isFinite(Number(micros))) return "unpriced";
    const n = Number(micros);
    if (n === 0) return "$0.00";
    const usd = n / MICROS;
    if (usd < 0.01) {
      return "$" + usd.toFixed(6).replace(/0+$/, "").replace(/\.$/, ".00");
    }
    return "$" + usd.toFixed(2);
  }

  function parseUsdMicrosStrict(text, maxMicros = Number.MAX_SAFE_INTEGER) {
    const raw = String(text ?? "").trim().replace(/^\$/, "");
    if (!raw) return { blank: true, valid: true, value: null };
    const num = Number(raw);
    if (!Number.isFinite(num) || num < 0) return { blank: false, valid: false, value: null };
    const micros = Math.round(num * MICROS);
    if (!Number.isSafeInteger(micros) || micros < 0 || micros > maxMicros) {
      return { blank: false, valid: false, value: null };
    }
    return { blank: false, valid: true, value: micros };
  }

  function formatTokens(count) {
    if (count === null || count === undefined) return "–";
    const n = Number(count);
    if (!Number.isFinite(n)) return "–";
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + "M";
    if (n >= 1_000) return (n / 1_000).toFixed(1) + "k";
    return String(n);
  }

  function create({
    profilesMount,
    dailyBudgetMount,
    studyBudgetMount,
    profilePill,
    profilePillText,
    usageChip,
    usageDialog,
    usageLedgerMount,
    multiplierHint,
    hooks,
  }) {
    let profiles = [];
    let roles = { main: null, review: null, auxiliary: null };
    let selectedProfileId = "";
    let roleWritePending = false;

    async function refreshProfiles() {
      try {
        const res = await hooks.api("/api/provider-profiles");
        profiles = Array.isArray(res.profiles) ? res.profiles : [];
        roles = Object.assign({ main: null, review: null, auxiliary: null }, res.roles || {});
        syncTopbarPill();
        renderProfilesStudio();
      } catch {
        // Profiles endpoint optional fallback
      }
    }

    function syncTopbarPill() {
      if (!profilePill || !profilePillText) return;
      const mainProf = roles.main ? profiles.find((p) => p.id === roles.main) : null;
      if (!mainProf) {
        profilePill.hidden = true;
        return;
      }
      profilePillText.textContent = `${mainProf.name} · ${mainProf.model.split("/").pop()}`;
      profilePill.hidden = false;
    }

    function renderProfilesStudio() {
      if (!profilesMount) return;
      profilesMount.replaceChildren();

      const head = el("div", "profiles-head");
      head.append(
        el("span", "overline", "Saved provider profiles & role routing"),
        el("small", "asset-card-meta", profiles.length ? `${profiles.length} saved` : "Save presets with separate keys & rates")
      );
      profilesMount.append(head);

      const bar = el("div", "profiles-bar");
      const sel = el("select");
      sel.setAttribute("aria-label", "Select saved provider profile");
      sel.append(new Option("— Load or create a named profile —", ""));
      for (const p of profiles) {
        const rateNote = p.pricing
          ? ` ($${(p.pricing.input_usd_micros_per_million / MICROS).toFixed(2)}/$${(p.pricing.output_usd_micros_per_million / MICROS).toFixed(2)} /1M)`
          : "";
        sel.append(new Option(`${p.name} · ${p.model}${rateNote}`, p.id, false, p.id === selectedProfileId));
      }

      const actions = el("div", "profiles-actions");
      const recBtn = el("button", "button-secondary", "✦ Recommended");
      recBtn.type = "button";
      recBtn.title = "Load recommended output tokens, reasoning, timeout, and vision settings for this model";
      const saveNewBtn = el("button", "button-secondary", "+ Save as profile");
      saveNewBtn.type = "button";
      const updateBtn = el("button", "button-secondary", "Update profile");
      updateBtn.type = "button";
      updateBtn.hidden = !selectedProfileId;
      const delBtn = el("button", "button-secondary", "Delete");
      delBtn.type = "button";
      delBtn.hidden = !selectedProfileId;
      actions.append(recBtn, saveNewBtn, updateBtn, delBtn);
      bar.append(sel, actions);
      profilesMount.append(bar);

      const currentProf = profiles.find((p) => p.id === selectedProfileId) || null;

      recBtn.addEventListener("click", async () => {
        const formVals = hooks.readSettingsFormValues ? hooks.readSettingsFormValues() : {};
        const url = (formVals.provider_url || (currentProf && currentProf.provider_url) || "").trim();
        const model = (formVals.model || (currentProf && currentProf.model) || "").trim();
        if (!model) {
          hooks.showToast("Select or enter a model ID first.");
          return;
        }
        recBtn.disabled = true;
        try {
          if (hooks.applyRecommendedForProfileModel) {
            await hooks.applyRecommendedForProfileModel(url, model);
          } else {
            const params = new URLSearchParams({ provider_url: url, model });
            await hooks.api("/api/model-recommendations?" + params.toString());
          }
          const shortModel = model.split("/").pop() || model;
          hooks.showToast(
            selectedProfileId
              ? `Loaded recommended settings for ${shortModel} — click Update profile to save.`
              : `Loaded recommended settings for ${shortModel}.`
          );
        } catch (error) {
          hooks.showToast(error.message || "Could not load model recommendations.");
        } finally {
          recBtn.disabled = false;
        }
      });

      const namePriceBox = el("div", "pricing-grid");
      const nameWrap = el("div");
      nameWrap.append(el("label", "field-label", "Profile name"));
      const nameInput = el("input");
      nameInput.type = "text";
      nameInput.maxLength = 80;
      nameInput.placeholder = "e.g. OpenRouter Sonnet, Local MLX";
      nameInput.value = currentProf ? currentProf.name : "";
      nameWrap.append(nameInput);

      const ratesWrap = el("div", "pricing-grid");
      ratesWrap.style.marginTop = "0";
      const inWrap = el("div");
      inWrap.append(el("label", "field-label", "Input $/1M tok"));
      const inRate = el("input");
      inRate.type = "number";
      inRate.min = "0";
      inRate.step = "0.01";
      inRate.placeholder = "e.g. 2.50 or 0";
      inRate.value = currentProf && currentProf.pricing
        ? String(currentProf.pricing.input_usd_micros_per_million / MICROS)
        : "";
      inWrap.append(inRate);

      const outWrap = el("div");
      outWrap.append(el("label", "field-label", "Output $/1M tok"));
      const outRate = el("input");
      outRate.type = "number";
      outRate.min = "0";
      outRate.step = "0.01";
      outRate.placeholder = "e.g. 2.50 or 0";
      outRate.value = currentProf && currentProf.pricing
        ? String(currentProf.pricing.output_usd_micros_per_million / MICROS)
        : "";
      outWrap.append(outRate);

      ratesWrap.append(inWrap, outWrap);
      namePriceBox.append(nameWrap, ratesWrap);
      profilesMount.append(namePriceBox);

      const buildPayloadFromForm = (profileName) => {
        const formVals = hooks.readSettingsFormValues();
        const inParsed = parseUsdMicrosStrict(inRate.value, MAX_RATE_MICROS);
        const outParsed = parseUsdMicrosStrict(outRate.value, MAX_RATE_MICROS);
        let pricing = null;
        if (!inParsed.blank || !outParsed.blank) {
          if (inParsed.blank || outParsed.blank) {
            throw new Error("Enter both Input and Output $/1M token rates, or leave both blank.");
          }
          if (!inParsed.valid || !outParsed.valid) {
            throw new Error("Token rates must be between $0 and $1,000,000 per 1M tokens.");
          }
          pricing = {
            input_usd_micros_per_million: inParsed.value,
            output_usd_micros_per_million: outParsed.value,
          };
        }
        const payload = {
          name: profileName,
          provider_url: formVals.provider_url,
          model: formVals.model,
          vision_supported: Boolean(formVals.vision_supported),
          code_max_tokens: Number.parseInt(String(formVals.code_max_tokens), 10) || 12000,
          reasoning_effort: formVals.reasoning_effort || "",
          request_timeout: Number.parseInt(String(formVals.request_timeout), 10) || 180,
          pricing,
        };
        if (formVals.api_key && formVals.api_key.trim()) {
          payload.api_key = formVals.api_key;
        } else if (formVals.clear_api_key) {
          payload.api_key = null;
        }
        return payload;
      };

      sel.addEventListener("change", () => {
        selectedProfileId = sel.value;
        const picked = profiles.find((p) => p.id === selectedProfileId) || null;
        hooks.applyProfileToSettingsForm(picked);
        renderProfilesStudio();
      });

      saveNewBtn.addEventListener("click", async () => {
        const nm = nameInput.value.trim();
        if (!nm) {
          nameInput.focus();
          hooks.showToast("Enter a profile name first (e.g. OpenRouter Sonnet).");
          return;
        }
        try {
          const created = await hooks.api("/api/provider-profiles", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(buildPayloadFromForm(nm)),
          });
          selectedProfileId = created.id;
          if (!roles.main) {
            await hooks.api("/api/provider-roles", {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ main: created.id, review: roles.review, auxiliary: roles.auxiliary }),
            });
          }
          await refreshProfiles();
          hooks.applyProfileToSettingsForm(created);
          hooks.broadcastChange("settings-changed");
          hooks.showToast(`Saved profile “${created.name}”.`);
        } catch (error) {
          hooks.showToast(error.message);
        }
      });

      updateBtn.addEventListener("click", async () => {
        if (!selectedProfileId) return;
        const nm = nameInput.value.trim() || (currentProf && currentProf.name) || "";
        try {
          const updated = await hooks.api("/api/provider-profiles/" + encodeURIComponent(selectedProfileId), {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(buildPayloadFromForm(nm)),
          });
          await refreshProfiles();
          hooks.applyProfileToSettingsForm(updated);
          hooks.broadcastChange("settings-changed");
          hooks.showToast(`Updated profile “${updated.name}”.`);
        } catch (error) {
          hooks.showToast(error.message);
        }
      });

      delBtn.addEventListener("click", async () => {
        if (!selectedProfileId) return;
        try {
          const nextRoles = {
            main: roles.main === selectedProfileId ? null : roles.main,
            review: roles.review === selectedProfileId ? null : roles.review,
            auxiliary: roles.auxiliary === selectedProfileId ? null : roles.auxiliary,
          };
          if (nextRoles.main !== roles.main || nextRoles.review !== roles.review || nextRoles.auxiliary !== roles.auxiliary) {
            await hooks.api("/api/provider-roles", {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(nextRoles),
            });
          }
          await hooks.api("/api/provider-profiles/" + encodeURIComponent(selectedProfileId), { method: "DELETE" });
          selectedProfileId = "";
          hooks.applyProfileToSettingsForm(null);
          await refreshProfiles();
          hooks.broadcastChange("settings-changed");
          hooks.showToast("Profile deleted.");
        } catch (error) {
          hooks.showToast(error.message);
        }
      });

      if (profiles.length > 0) {
        const roleBox = el("div", "roles-grid");
        const roleSelects = [];
        const roleMeta = [
          ["main", "Main role (Build & Edit)", "Default settings"],
          ["review", "Review role (Visual judge)", "Follow Main / Review model"],
          ["auxiliary", "Auxiliary (Directions & Enhance)", "Follow Main"],
        ];
        for (const [roleKey, label, emptyLabel] of roleMeta) {
          const col = el("div");
          col.append(el("label", "field-label", label));
          const rSel = el("select");
          rSel.disabled = roleWritePending;
          rSel.append(new Option(emptyLabel, ""));
          for (const p of profiles) {
            rSel.append(new Option(p.name, p.id, false, roles[roleKey] === p.id));
          }
          roleSelects.push([roleKey, rSel]);
          rSel.addEventListener("change", async () => {
            if (roleWritePending) return;
            roleWritePending = true;
            roleSelects.forEach(([, s]) => { s.disabled = true; });
            const next = { main: null, review: null, auxiliary: null };
            for (const [rk, s] of roleSelects) next[rk] = s.value || null;
            try {
              const res = await hooks.api("/api/provider-roles", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(next),
              });
              roles = Object.assign({ main: null, review: null, auxiliary: null }, res.roles || {});
              syncTopbarPill();
              hooks.broadcastChange("settings-changed");
              hooks.showToast("Updated role routing.");
            } catch (error) {
              hooks.showToast(error.message);
            } finally {
              roleWritePending = false;
              await refreshProfiles();
            }
          });
          col.append(rSel);
          roleBox.append(col);
        }
        profilesMount.append(roleBox);
      }
    }

    async function renderBudgetBox(container, { title, subtitle, getPath, putPath }) {
      if (!container) return;
      container.replaceChildren();
      let budget;
      try {
        budget = await hooks.api(getPath);
      } catch {
        return;
      }
      const card = el("div", "budget-card");
      card.append(el("p", "overline", title));
      const used = Number(budget.used_usd_micros || 0);
      const held = Number(budget.reserved_usd_micros || 0);
      const limit = budget.limit_usd_micros;

      const summary = el("p", "field-hint");
      summary.style.margin = "4px 0";
      if (limit !== null && limit !== undefined) {
        const pct = limit > 0 ? Math.min(100, Math.round(((used + held) / limit) * 100)) : 100;
        summary.textContent = `Spent ${formatUsdMicros(used)}`
          + (held > 0 ? ` (${formatUsdMicros(held)} reserved)` : "")
          + ` of ${formatUsdMicros(limit)} cap`;
        const meter = el("div", "budget-meter" + (pct >= 85 ? " is-warn" : ""));
        const fill = el("span");
        fill.style.width = pct + "%";
        meter.append(fill);
        card.append(summary, meter);
      } else {
        summary.textContent = `Spent ${formatUsdMicros(used)} · No cap set (${subtitle})`;
        card.append(summary);
      }

      const row = el("div", "budget-row");
      const input = el("input");
      input.type = "number";
      input.min = "0";
      input.step = "0.25";
      input.placeholder = "No limit ($)";
      input.setAttribute("aria-label", title + " in USD");
      if (limit !== null && limit !== undefined) input.value = String(limit / MICROS);

      const saveBtn = el("button", "button-secondary", "Set cap");
      saveBtn.type = "button";
      saveBtn.addEventListener("click", async () => {
        const parsed = parseUsdMicrosStrict(input.value);
        if (!parsed.valid) {
          hooks.showToast("Enter a valid nonnegative dollar amount or clear the field to remove the cap.");
          return;
        }
        try {
          await hooks.api(putPath, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ limit_usd_micros: parsed.value }),
          });
          await renderBudgetBox(container, { title, subtitle, getPath, putPath });
          hooks.showToast(parsed.value === null ? `${title} removed.` : `${title} set to ${formatUsdMicros(parsed.value)}.`);
        } catch (error) {
          if (!handleBudgetError(error)) hooks.showToast(error.message);
        }
      });

      row.append(input, saveBtn);
      if (limit !== null && limit !== undefined) {
        const clearBtn = el("button", "button-text", "Clear cap");
        clearBtn.type = "button";
        clearBtn.addEventListener("click", async () => {
          input.value = "";
          saveBtn.click();
        });
        row.append(clearBtn);
      }
      card.append(row);
      container.append(card);
    }

    function updateMultiplierHint({ autoRepair, reviewEnabled, autoImprove, autoSuggestions }) {
      if (!multiplierHint) return;
      let maxCalls = 1;
      const parts = ["1 build"];
      if (autoRepair) { maxCalls += 1; parts.push("up to 1 repair"); }
      if (autoSuggestions) { maxCalls += 1; parts.push("1 next-steps call"); }
      if (reviewEnabled) {
        maxCalls += 1;
        parts.push("1 visual review");
        if (autoImprove) {
          maxCalls += 2;
          parts.push("up to 1 auto-improve + re-review");
        }
      }
      if (maxCalls >= 4) {
        multiplierHint.textContent = `Call multiplier notice: a single generation may run up to ${maxCalls} model calls (${parts.join(" + ")}).`;
        multiplierHint.hidden = false;
      } else {
        multiplierHint.hidden = true;
      }
    }

    function renderUsageChip(revision) {
      if (!usageChip) return;
      const u = revision && revision.usage;
      if (!u || !u.attempts) {
        usageChip.hidden = true;
        return;
      }
      const hasKnownTokens = u.prompt_tokens != null || u.completion_tokens != null;
      const totalTok = (Number(u.prompt_tokens) || 0) + (Number(u.completion_tokens) || 0);
      const tokPart = hasKnownTokens
        ? formatTokens(totalTok) + " tok"
        : u.unknown_attempts > 0 ? "usage unknown" : "0 tok";

      let costPart = "";
      if (u.estimated_usd_micros != null) {
        costPart = formatUsdMicros(u.estimated_usd_micros);
      } else if (u.unpriced_attempts > 0) {
        costPart = "unpriced";
      }
      usageChip.textContent = [tokPart, costPart].filter(Boolean).join(" · ");
      usageChip.classList.toggle("is-warn", Boolean(u.unknown_attempts > 0));
      usageChip.hidden = false;
    }

    async function openUsageLedger(projectId) {
      if (!usageDialog || !usageLedgerMount) return;
      usageLedgerMount.replaceChildren(el("p", "field-hint", "Loading metered usage ledger…"));
      if (!usageDialog.open) usageDialog.showModal();

      try {
        const query = projectId ? `?project_id=${encodeURIComponent(projectId)}&group_by=purpose` : "?group_by=purpose";
        const data = await hooks.api("/api/usage" + query);
        usageLedgerMount.replaceChildren();

        const tot = data.total || {};
        const cards = el("div", "usage-summary-cards");

        const totalKnownTok = (tot.prompt_tokens != null || tot.completion_tokens != null)
          ? formatTokens((Number(tot.prompt_tokens) || 0) + (Number(tot.completion_tokens) || 0))
          : tot.unknown_attempts ? "Unknown" : "0";

        const makeStat = (label, value, sub) => {
          const c = el("div", "usage-stat-card");
          c.append(el("small", "", label), el("strong", "", value));
          if (sub) c.append(el("span", "asset-card-meta", sub));
          return c;
        };

        cards.append(
          makeStat(
            projectId ? "Study tokens" : "All-time tokens",
            totalKnownTok,
            `${tot.reported_attempts || 0} reported / ${tot.attempts || 0} calls`
          ),
          makeStat(
            "Reasoning tokens",
            tot.reasoning_tokens != null ? formatTokens(tot.reasoning_tokens) : "–",
            tot.unknown_attempts ? `${tot.unknown_attempts} unreported call(s)` : "Included in completion"
          ),
          makeStat(
            "Estimated spend",
            tot.estimated_usd_micros != null ? formatUsdMicros(tot.estimated_usd_micros) : (tot.unpriced_attempts ? "Unpriced" : "$0.00"),
            tot.unpriced_attempts ? `${tot.unpriced_attempts} call(s) without profile rate` : "Configured profile rates"
          )
        );
        usageLedgerMount.append(cards);

        const groups = data.groups || [];
        if (groups.length) {
          const table = el("table", "usage-table");
          const thead = document.createElement("thead");
          const hr = document.createElement("tr");
          for (const h of ["Stage / Purpose", "Calls", "Input tok", "Output tok", "Est. USD"]) {
            hr.append(el("th", "", h));
          }
          thead.append(hr);
          const tbody = document.createElement("tbody");
          for (const g of groups) {
            const gu = g.usage || {};
            const tr = document.createElement("tr");
            tr.append(
              el("td", "", g.key || "other"),
              el("td", "", String(gu.attempts || 0)),
              el("td", "", formatTokens(gu.prompt_tokens)),
              el("td", "", formatTokens(gu.completion_tokens)),
              el("td", "", gu.estimated_usd_micros != null ? formatUsdMicros(gu.estimated_usd_micros) : (gu.unpriced_attempts ? "unpriced" : "–"))
            );
            tbody.append(tr);
          }
          table.append(thead, tbody);
          usageLedgerMount.append(table);
        } else {
          usageLedgerMount.append(el("p", "field-hint", "No metered provider calls recorded for this scope yet."));
        }
      } catch (error) {
        usageLedgerMount.replaceChildren(el("p", "form-error", error.message));
      }
    }

    function handleBudgetError(error) {
      if (!error || (error.code !== "budget_exceeded" && error.code !== "budget_unpriced")) return false;
      const scopeLabel = error.scope === "study"
        ? "Study spend cap"
        : error.scope === "daily"
          ? "Daily UTC spend cap"
          : "Spend budget";
      const detailTxt = error.detail || error.message || "";
      const msg = error.code === "budget_unpriced"
        ? `${scopeLabel} blocked this call: ${detailTxt ? detailTxt + " " : ""}Set Input & Output $/1M token rates on the active profile (or adjust the cap if earlier unpriced calls exist in this window).`
        : error.limit_usd_micros != null
          ? `${scopeLabel} reached (${formatUsdMicros(error.available_usd_micros)} available of ${formatUsdMicros(error.limit_usd_micros)}).`
          : `${scopeLabel} reached. ${detailTxt}`;
      hooks.showToast(msg.trim());
      return true;
    }

    if (profilePill) profilePill.addEventListener("click", () => hooks.onOpenSettings());
    if (usageChip) usageChip.addEventListener("click", () => openUsageLedger(hooks.getProjectId()));

    return {
      refreshProfiles,
      refreshDailyBudget() {
        return renderBudgetBox(dailyBudgetMount, {
          title: "Daily UTC spend cap",
          subtitle: "resets 00:00 UTC",
          getPath: "/api/budget",
          putPath: "/api/budget",
        });
      },
      refreshStudyBudget(projectId) {
        if (!projectId) return Promise.resolve();
        return renderBudgetBox(studyBudgetMount, {
          title: "Study lifetime spend cap",
          subtitle: "applies to this study",
          getPath: "/api/projects/" + encodeURIComponent(projectId) + "/budget",
          putPath: "/api/projects/" + encodeURIComponent(projectId) + "/budget",
        });
      },
      updateMultiplierHint,
      renderUsageChip,
      openUsageLedger,
      handleBudgetError,
      getProfiles() {
        return profiles.slice();
      },
      getRoles() {
        return { ...roles };
      },
      async assignMainProfile(profileId) {
        const res = await hooks.api("/api/provider-roles", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ main: profileId || null, review: roles.review, auxiliary: roles.auxiliary }),
        });
        roles = Object.assign({ main: null, review: null, auxiliary: null }, res.roles || {});
        syncTopbarPill();
        hooks.broadcastChange("settings-changed");
      },
    };
  }

  window.StudioTelemetry = { create, formatUsdMicros };
})();
