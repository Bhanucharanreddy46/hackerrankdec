/* Proof & Pace · Gemini Studio Client Modules */
(function () {
  const escHtml = (s) =>
    String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        const comma = result.indexOf(',');
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = () => reject(new Error('Could not read file'));
      reader.readAsDataURL(file);
    });
  }

  function showStudioError(id, message) {
    const el = document.getElementById(id);
    if (!el) return;
    if (!message) {
      el.hidden = true;
      el.textContent = '';
    } else {
      el.hidden = false;
      el.textContent = message;
    }
  }

  function notify(msg) {
    if (typeof window.toast === 'function') window.toast(msg);
  }

  // =========================================================================
  // 1. CREATE EDITABLE LAYERS (Nano Banana 3 v1beta + DOMPurify SVG Editor)
  // =========================================================================

  const STARTER_CAMPAIGN_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540" width="960" height="540">
  <g id="layer-background" data-name="Background Canvas">
    <rect x="0" y="0" width="960" height="540" rx="18" fill="#070b10"/>
    <circle cx="820" cy="110" r="210" fill="#2f855a" opacity="0.24"/>
    <circle cx="140" cy="480" r="170" fill="#46a775" opacity="0.18"/>
  </g>
  <g id="layer-card-panel" data-name="Evidence Card">
    <rect x="52" y="54" width="540" height="432" rx="18" fill="#0d141c" stroke="#52d197" stroke-opacity="0.45" stroke-width="1.5"/>
    <rect x="84" y="54" width="64" height="3" rx="1.5" fill="#6ee7b7"/>
    <rect x="84" y="92" width="234" height="30" rx="15" fill="#10201d" stroke="#52d197" stroke-opacity="0.4" stroke-width="1"/>
  </g>
  <g id="layer-badge-copy" data-name="Eyebrow Tag">
    <text x="104" y="112" font-family="Plus Jakarta Sans, sans-serif" font-size="13" font-weight="700" fill="#6ee7b7">Q2 PAID SOCIAL · NORTH</text>
  </g>
  <g id="layer-headline" data-name="Headline &amp; Subcopy">
    <text x="84" y="196" font-family="Plus Jakarta Sans, sans-serif" font-size="44" font-weight="800" fill="#ffffff">Scale what passes</text>
    <text x="84" y="248" font-family="Plus Jakarta Sans, sans-serif" font-size="44" font-weight="800" fill="#6ee7b7">every guardrail.</text>
    <text x="84" y="302" font-family="DM Sans, sans-serif" font-size="18" fill="#9ea1b0">$40 cost per fulfilled order · 5.0% settled returns</text>
  </g>
  <g id="layer-cta" data-name="Primary CTA Button">
    <rect x="84" y="366" width="248" height="54" rx="27" fill="#0f1c1c" stroke="#52d197" stroke-width="1.6"/>
    <text x="128" y="400" font-family="Plus Jakarta Sans, sans-serif" font-size="17" font-weight="700" fill="#ffffff">Review Rollout Plan</text>
  </g>
  <g id="layer-metric-accent" data-name="KPI Callout">
    <rect x="634" y="168" width="268" height="204" rx="18" fill="#0e161f" stroke="#52d197" stroke-opacity="0.55" stroke-width="1.5"/>
    <rect x="664" y="168" width="52" height="3" rx="1.5" fill="#f3d08a"/>
    <text x="664" y="218" font-family="Plus Jakarta Sans, sans-serif" font-size="13" font-weight="700" fill="#f3d08a">ALLOCATED ROLLOUT</text>
    <text x="664" y="286" font-family="Plus Jakarta Sans, sans-serif" font-size="54" font-weight="800" fill="#ffffff">81%</text>
    <text x="664" y="330" font-family="DM Sans, sans-serif" font-size="15" fill="#c7c9d6">95% Wilson CI within 8% limit</text>
  </g>
</svg>`;

  const layersState = {
    selectedLayerIdx: 0,
    hasSvg: false,
    lastImageDataUrl: null,
    referenceImage: null,
  };

  function getMountedSvg() {
    return document.querySelector('#layerSvgStage svg');
  }

  function getTopLevelLayers(svgEl) {
    if (!svgEl) return [];
    const directGroups = Array.from(svgEl.children).filter((el) => el.tagName.toLowerCase() === 'g');
    if (directGroups.length > 0) return directGroups;
    return Array.from(svgEl.querySelectorAll('g'));
  }

  function rgbToHex(colorStr, fallback = '#246145') {
    if (!colorStr || colorStr === 'none' || colorStr === 'transparent') return fallback;
    if (/^#[0-9a-f]{6}$/i.test(colorStr)) return colorStr;
    if (/^#[0-9a-f]{3}$/i.test(colorStr)) {
      return (
        '#' +
        colorStr
          .slice(1)
          .split('')
          .map((c) => c + c)
          .join('')
      );
    }
    const m = colorStr.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/i);
    if (m) {
      const hex = [m[1], m[2], m[3]]
        .map((n) => Number(n).toString(16).padStart(2, '0'))
        .join('');
      return `#${hex}`;
    }
    return fallback;
  }

  function renderLayerInspector() {
    const svg = getMountedSvg();
    const layersList = document.getElementById('svgLayersList');
    const textList = document.getElementById('svgTextsList');
    const selectedLabel = document.getElementById('selectedLayerName');
    const fillPicker = document.getElementById('layerFillColor');
    const strokePicker = document.getElementById('layerStrokeColor');
    const exportBtn = document.getElementById('exportSvgBtn');

    if (!svg) {
      layersState.hasSvg = false;
      if (exportBtn) exportBtn.disabled = !layersState.lastImageDataUrl;
      if (layersList) layersList.innerHTML = '<div class="worklist-empty">Generate a Layered SVG or load an SVG file to inspect &lt;g&gt; layers.</div>';
      if (textList) textList.innerHTML = '<div class="worklist-empty">Editable &lt;text&gt; nodes will appear here.</div>';
      if (selectedLabel) selectedLabel.textContent = 'No layer selected';
      return;
    }

    layersState.hasSvg = true;
    if (exportBtn) exportBtn.disabled = false;

    const groups = getTopLevelLayers(svg);
    if (layersState.selectedLayerIdx >= groups.length) {
      layersState.selectedLayerIdx = Math.max(0, groups.length - 1);
    }

    if (layersList) {
      layersList.replaceChildren();
      if (!groups.length) {
        layersList.innerHTML = '<div class="worklist-empty">No &lt;g&gt; groups found in this SVG.</div>';
      } else {
        groups.forEach((group, idx) => {
          const row = document.createElement('div');
          row.className = `layer-item${idx === layersState.selectedLayerIdx ? ' selected' : ''}`;

          const toggle = document.createElement('input');
          toggle.type = 'checkbox';
          toggle.checked = group.style.display !== 'none' && group.getAttribute('visibility') !== 'hidden';
          toggle.title = 'Toggle layer visibility';
          toggle.addEventListener('change', () => {
            group.style.display = toggle.checked ? '' : 'none';
          });

          const name = document.createElement('span');
          name.className = 'layer-item-name';
          name.textContent = group.getAttribute('data-name') || group.getAttribute('id') || `Layer ${idx + 1}`;
          name.addEventListener('click', () => {
            layersState.selectedLayerIdx = idx;
            renderLayerInspector();
          });

          const upBtn = document.createElement('button');
          upBtn.type = 'button';
          upBtn.className = 'layer-btn';
          upBtn.textContent = '↑';
          upBtn.title = 'Move layer backward';
          upBtn.disabled = idx === 0;
          upBtn.addEventListener('click', () => {
            if (idx > 0 && group.parentNode) {
              group.parentNode.insertBefore(group, groups[idx - 1]);
              layersState.selectedLayerIdx = idx - 1;
              renderLayerInspector();
            }
          });

          const downBtn = document.createElement('button');
          downBtn.type = 'button';
          downBtn.className = 'layer-btn';
          downBtn.textContent = '↓';
          downBtn.title = 'Move layer forward';
          downBtn.disabled = idx === groups.length - 1;
          downBtn.addEventListener('click', () => {
            if (idx < groups.length - 1 && group.parentNode) {
              group.parentNode.insertBefore(groups[idx + 1], group);
              layersState.selectedLayerIdx = idx + 1;
              renderLayerInspector();
            }
          });

          row.append(toggle, name, upBtn, downBtn);
          layersList.appendChild(row);
        });
      }
    }

    const activeGroup = groups[layersState.selectedLayerIdx] || null;
    if (selectedLabel) {
      selectedLabel.textContent = activeGroup
        ? activeGroup.getAttribute('data-name') || activeGroup.getAttribute('id') || `Layer ${layersState.selectedLayerIdx + 1}`
        : 'All SVG shapes';
    }
    if (activeGroup && fillPicker && strokePicker) {
      const shape = activeGroup.querySelector('rect,circle,ellipse,path,polygon,text') || activeGroup;
      fillPicker.value = rgbToHex(shape.getAttribute('fill'), '#246145');
      strokePicker.value = rgbToHex(shape.getAttribute('stroke'), '#183c2c');
    }

    if (textList) {
      textList.replaceChildren();
      const textNodes = Array.from(svg.querySelectorAll('text'));
      if (!textNodes.length) {
        textList.innerHTML = '<div class="worklist-empty">No &lt;text&gt; elements in this graphic.</div>';
      } else {
        textNodes.forEach((node, idx) => {
          const wrap = document.createElement('div');
          wrap.className = 'text-edit-row';
          const lbl = document.createElement('label');
          const parentGroup = node.closest('g');
          const groupTag = parentGroup ? parentGroup.getAttribute('data-name') || parentGroup.getAttribute('id') || '' : '';
          lbl.textContent = `Text #${idx + 1}${groupTag ? ` · ${groupTag}` : ''}`;
          const input = document.createElement('input');
          input.type = 'text';
          input.value = node.textContent || '';
          input.addEventListener('input', () => {
            node.textContent = input.value;
          });
          wrap.append(lbl, input);
          textList.appendChild(wrap);
        });
      }
    }
  }

  function mountSanitizedSvg(rawSvg, statusLabel) {
    const stage = document.getElementById('layerSvgStage');
    if (!stage) return;
    if (!window.DOMPurify) {
      showStudioError('layersError', 'DOMPurify failed to load; refusing to mount unsanitized SVG.');
      return;
    }
    const clean = window.DOMPurify.sanitize(rawSvg, { USE_PROFILES: { svg: true } });
    stage.innerHTML = clean;
    layersState.selectedLayerIdx = 0;
    layersState.lastImageDataUrl = null;
    const badge = document.getElementById('layersStageBadge');
    if (badge && statusLabel) badge.textContent = statusLabel;
    renderLayerInspector();
  }

  function mountRasterImage(dataUrl, statusLabel) {
    const stage = document.getElementById('layerSvgStage');
    if (!stage) return;
    stage.innerHTML = '';
    const img = document.createElement('img');
    img.src = dataUrl;
    img.alt = 'Generated Nano Banana 3 asset';
    stage.appendChild(img);
    layersState.lastImageDataUrl = dataUrl;
    const badge = document.getElementById('layersStageBadge');
    if (badge && statusLabel) badge.textContent = statusLabel;
    renderLayerInspector();
  }

  function initLayersStudio() {
    if (document.getElementById('layersForm')?.dataset.wired) return;
    const form = document.getElementById('layersForm');
    if (!form) return;
    form.dataset.wired = '1';

    // Load starter editable SVG canvas by default so users can inspect/edit layers immediately
    mountSanitizedSvg(STARTER_CAMPAIGN_SVG, 'Starter editable SVG · DOMPurify sanitized');

    const refInput = document.getElementById('layerRefImage');
    if (refInput) {
      refInput.addEventListener('change', async () => {
        const file = refInput.files?.[0];
        if (!file) {
          layersState.referenceImage = null;
          return;
        }
        layersState.referenceImage = {
          base64: await readFileAsBase64(file),
          mimeType: file.type || 'image/png',
          name: file.name,
        };
      });
    }

    const uploadSvgInput = document.getElementById('uploadLocalSvg');
    if (uploadSvgInput) {
      uploadSvgInput.addEventListener('change', async () => {
        const file = uploadSvgInput.files?.[0];
        if (!file) return;
        const text = await file.text();
        showStudioError('layersError', '');
        mountSanitizedSvg(text, `Uploaded SVG · ${file.name}`);
        notify(`Loaded ${file.name} into the sanitized layer editor.`);
      });
    }

    document.getElementById('loadStarterSvgBtn')?.addEventListener('click', () => {
      showStudioError('layersError', '');
      mountSanitizedSvg(STARTER_CAMPAIGN_SVG, 'Starter editable SVG · DOMPurify sanitized');
    });

    document.getElementById('applyLayerFillBtn')?.addEventListener('click', () => {
      const svg = getMountedSvg();
      const color = document.getElementById('layerFillColor')?.value;
      if (!svg || !color) return;
      const groups = getTopLevelLayers(svg);
      const target = groups[layersState.selectedLayerIdx] || svg;
      const shapes = target.querySelectorAll('rect,circle,ellipse,path,polygon,text');
      if (shapes.length) {
        shapes.forEach((s) => {
          if (s.getAttribute('fill') !== 'none') s.setAttribute('fill', color);
        });
      } else {
        target.setAttribute('fill', color);
      }
      notify('Applied fill color to selected layer.');
    });

    document.getElementById('applyLayerStrokeBtn')?.addEventListener('click', () => {
      const svg = getMountedSvg();
      const color = document.getElementById('layerStrokeColor')?.value;
      if (!svg || !color) return;
      const groups = getTopLevelLayers(svg);
      const target = groups[layersState.selectedLayerIdx] || svg;
      const shapes = target.querySelectorAll('rect,circle,ellipse,path,polygon');
      shapes.forEach((s) => {
        s.setAttribute('stroke', color);
        if (!s.getAttribute('stroke-width')) s.setAttribute('stroke-width', '2');
      });
      notify('Applied stroke color to selected layer.');
    });

    document.getElementById('exportSvgBtn')?.addEventListener('click', () => {
      const svg = getMountedSvg();
      if (svg) {
        const serialized = new XMLSerializer().serializeToString(svg);
        const blob = new Blob([serialized], { type: 'image/svg+xml;charset=utf-8' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'proof-and-pace-layers.svg';
        a.click();
        URL.revokeObjectURL(a.href);
        notify('Exported edited .svg file.');
      } else if (layersState.lastImageDataUrl) {
        const a = document.createElement('a');
        a.href = layersState.lastImageDataUrl;
        a.download = 'proof-and-pace-asset.png';
        a.click();
        notify('Exported generated PNG.');
      }
    });

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showStudioError('layersError', '');
      const btn = document.getElementById('generateLayersBtn');
      const prompt = document.getElementById('layersPrompt')?.value?.trim() || '';
      const mode = document.getElementById('layersMode')?.value || 'svg_layering';
      const aspectRatio = document.getElementById('layersAspect')?.value || '16:9';
      const thinkingLevel = document.getElementById('layersThinking')?.value || 'MEDIUM';

      if (!prompt) {
        showStudioError('layersError', 'Enter a creative brief to generate.');
        return;
      }

      if (btn) {
        btn.disabled = true;
        btn.textContent = 'Generating with Nano Banana 3…';
      }
      try {
        const res = await fetch('/api/gemini/layers', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            prompt,
            mode,
            aspectRatio,
            imageSize: '1K',
            thinkingLevel,
            referenceImageBase64: layersState.referenceImage?.base64,
            referenceImageMimeType: layersState.referenceImage?.mimeType,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Generation failed');

        if (data.svg) {
          mountSanitizedSvg(data.svg, `Nano Banana 3 · Layered SVG (${aspectRatio})`);
          notify('Layered SVG generated and sanitized.');
        } else if (data.previewDataUrl) {
          mountRasterImage(data.previewDataUrl, `Nano Banana 3 · ${mode === 'transparent_cutout' ? 'Transparent Cutout' : 'Image'}`);
          notify('Image generated.');
        }
      } catch (err) {
        showStudioError('layersError', err instanceof Error ? err.message : String(err));
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = 'Generate with Nano Banana 3';
        }
      }
    });
  }

  // =========================================================================
  // 2. SORT, SCORE & DECIDE (Decisions API · gemini-decision-1)
  // =========================================================================

  const decisionState = {
    attachment: null,
    questions: {
      guardrail_compliant: {
        type: 'noul',
        instructions: 'Does the evidence confirm the candidate meets all stated return/refund/quality guardrails?',
        criteria: {
          true_description: 'Observed metrics are settled and stay within the stated guardrail threshold.',
          false_description: 'Metrics breach the limit, are unsettled, or lack required denominators.',
        },
      },
      recommended_action: {
        type: 'choice',
        instructions: 'Which budget rollout action is best supported by this campaign evidence?',
        criteria: {
          approve_scale: 'Evidence is settled and passes guardrails; safe to fund within cap.',
          hold_and_monitor: 'Promising signals, but evidence window is still maturing or uncertain.',
          pause_or_rework: 'Clear guardrail breach or negative efficiency; pause spend and revise.',
          other: 'Requires manual escalation or missing core fields.',
        },
      },
      rollout_readiness: {
        type: 'score',
        instructions: 'Rate overall rollout readiness on this ordered rubric (lowest to highest).',
        criteria: [
          'Blocked: breaches guardrail or ineligible placement.',
          'High risk: missing critical evidence or immature return window.',
          'Conditional: passes core limit with tight headroom or small sample.',
          'Launch ready: settled outcomes, strong efficiency, clear guardrail margin.',
        ],
      },
    },
  };

  function renderDecisionQuestionList() {
    const host = document.getElementById('decisionQuestionsList');
    if (!host) return;
    host.replaceChildren();
    Object.entries(decisionState.questions).forEach(([key, q]) => {
      const chip = document.createElement('div');
      chip.className = 'question-chip';
      const detail =
        q.type === 'noul'
          ? 'Yes/No probability (noul)'
          : q.type === 'choice'
          ? `Choice (${Object.keys(q.criteria).length} options)`
          : `Ordered rubric (${q.criteria.length} levels)`;
      chip.innerHTML = `<div><strong>${escHtml(key)}</strong> <span class="tag">${escHtml(q.type)}</span><small>${escHtml(q.instructions)} · ${escHtml(detail)}</small></div>`;
      const rm = document.createElement('button');
      rm.type = 'button';
      rm.className = 'layer-btn';
      rm.textContent = '×';
      rm.title = `Remove ${key}`;
      rm.addEventListener('click', () => {
        if (Object.keys(decisionState.questions).length <= 1) {
          notify('Keep at least one decision question.');
          return;
        }
        delete decisionState.questions[key];
        renderDecisionQuestionList();
      });
      chip.appendChild(rm);
      host.appendChild(chip);
    });
  }

  function renderDecisionResults(payload) {
    const out = document.getElementById('decisionResults');
    if (!out) return;
    const answers = payload.answers || {};
    const entries = Object.entries(answers);
    if (!entries.length) {
      out.innerHTML = '<div class="worklist-empty">No answers returned.</div>';
      return;
    }

    const cards = entries
      .map(([key, ans]) => {
        const q = decisionState.questions[key];
        const title = q ? q.instructions : key;
        const confPct = Math.round(Number(ans.confidence || 0) * 1000) / 10;

        if (ans.type === 'noul') {
          const pYes = Math.round(Number(ans.noul || 0) * 1000) / 10;
          const badgeClass = pYes >= 70 ? '' : pYes >= 40 ? 'warn' : 'fail';
          const verdict = pYes >= 50 ? 'Likely YES' : 'Likely NO';
          return `<div class="decision-card">
            <div class="decision-card-head">
              <div><strong>${escHtml(key)} · ${verdict}</strong><small>${escHtml(title)}</small></div>
              <span class="mini-badge ${badgeClass}">P(yes) ${pYes}% · conf ${confPct}%</span>
            </div>
            <div class="prob-bar-track"><div class="prob-bar-fill ${badgeClass}" style="width:${pYes}%"></div></div>
          </div>`;
        }

        if (ans.type === 'choice') {
          const probs = Object.entries(ans.probabilities || {}).sort((a, b) => Number(b[1]) - Number(a[1]));
          const target = Number(ans.confidence || 0) >= 0.7 ? ans.choice : `${ans.choice} (review · conf < 70%)`;
          return `<div class="decision-card">
            <div class="decision-card-head">
              <div><strong>${escHtml(key)} → ${escHtml(target)}</strong><small>${escHtml(title)}</small></div>
              <span class="mini-badge ${Number(ans.confidence || 0) >= 0.7 ? '' : 'warn'}">Choice · conf ${confPct}%</span>
            </div>
            <div class="prob-grid">
              ${probs
                .map(([opt, p]) => {
                  const pct = Math.round(Number(p) * 1000) / 10;
                  return `<div class="prob-row"><span>${escHtml(opt)}</span><div class="prob-bar-track"><div class="prob-bar-fill" style="width:${pct}%"></div></div><b>${pct}%</b></div>`;
                })
                .join('')}
            </div>
          </div>`;
        }

        if (ans.type === 'score') {
          const legend = ans.legend || {};
          const maxIdx = Math.max(1, Object.keys(legend).length - 1);
          const normPct = Math.round((Number(ans.score || 0) / maxIdx) * 1000) / 10;
          const probs = Object.entries(ans.probabilities || {}).sort((a, b) => Number(a[0]) - Number(b[0]));
          return `<div class="decision-card">
            <div class="decision-card-head">
              <div><strong>${escHtml(key)} · Expected ${Number(ans.score || 0).toFixed(2)} / ${maxIdx} (${normPct}%)</strong><small>${escHtml(title)}</small></div>
              <span class="mini-badge ${normPct >= 65 ? '' : normPct >= 35 ? 'warn' : 'fail'}">Rubric · conf ${confPct}%</span>
            </div>
            <div class="prob-grid">
              ${probs
                .map(([lvl, p]) => {
                  const pct = Math.round(Number(p) * 1000) / 10;
                  const lbl = legend[lvl] ? `${lvl}: ${legend[lvl]}` : `Level ${lvl}`;
                  return `<div class="prob-row"><span title="${escHtml(lbl)}">${escHtml(lbl)}</span><div class="prob-bar-track"><div class="prob-bar-fill" style="width:${pct}%"></div></div><b>${pct}%</b></div>`;
                })
                .join('')}
            </div>
          </div>`;
        }

        return '';
      })
      .join('');

    const usageLine = payload.usage
      ? `<div class="review-note">Model: <code>${escHtml(payload.model)}</code> · Output tokens: <b>0</b> (calibrated probability evaluation)</div>`
      : `<div class="review-note">Model: <code>${escHtml(payload.model)}</code> · Zero generated output tokens</div>`;

    out.innerHTML = `<div class="decision-cards">${cards}</div>${usageLine}`;
  }

  function initDecisionEngine() {
    if (document.getElementById('decisionForm')?.dataset.wired) return;
    const form = document.getElementById('decisionForm');
    if (!form) return;
    form.dataset.wired = '1';

    renderDecisionQuestionList();

    // Populate case preset selector from /api/cases
    fetch('/api/cases?limit=25')
      .then((r) => r.json())
      .then((data) => {
        const sel = document.getElementById('decisionCasePreset');
        if (!sel || !Array.isArray(data.cases)) return;
        data.cases.forEach((c) => {
          const opt = document.createElement('option');
          opt.value = c.case_id;
          opt.textContent = `${c.client || c.client_name || 'Client'} · ${c.case_id} ($${Number(c.budget_usd || 0).toLocaleString()})`;
          sel.appendChild(opt);
        });
      })
      .catch(() => {});

    document.getElementById('decisionCasePreset')?.addEventListener('change', async (ev) => {
      const cid = ev.target.value;
      if (!cid) return;
      try {
        const res = await fetch(`/api/cases/${encodeURIComponent(cid)}`);
        const d = await res.json();
        if (!res.ok) return;
        const r = d.request;
        const p = d.plan;
        const ta = document.getElementById('decisionInput');
        if (ta) {
          ta.value =
            `Client: ${r.client_name} (${r.campaign_id}, ${r.case_id})\n` +
            `Objective: ${r.objective.replaceAll('_', ' ')} | Budget: $${r.budget_usd} | Cutoff: ${r.as_of}\n` +
            `Guardrail: ${r.secondary_metric} ${r.secondary_operator} ${r.secondary_limit_pct}%\n` +
            `Allocated: $${(r.budget_usd - p.unallocated_budget_usd).toFixed(0)} | Held: $${p.unallocated_budget_usd}\n` +
            `Rationale: ${p.rationale}`;
        }
      } catch {}
    });

    document.getElementById('decisionAttachment')?.addEventListener('change', async (ev) => {
      const file = ev.target.files?.[0];
      if (!file) {
        decisionState.attachment = null;
        return;
      }
      decisionState.attachment = {
        dataBase64: await readFileAsBase64(file),
        mimeType: file.type || (file.name.endsWith('.pdf') ? 'application/pdf' : 'image/jpeg'),
        name: file.name,
      };
    });

    document.getElementById('addCustomQuestionBtn')?.addEventListener('click', () => {
      const key = (document.getElementById('customQKey')?.value || '').trim().replace(/[^A-Za-z0-9_-]/g, '_');
      const type = document.getElementById('customQType')?.value || 'noul';
      const instructions = (document.getElementById('customQInstructions')?.value || '').trim();
      const rawCrit = (document.getElementById('customQCriteria')?.value || '').trim();
      if (!key || !instructions) {
        notify('Enter both a question key and instructions.');
        return;
      }
      if (type === 'noul') {
        decisionState.questions[key] = { type: 'noul', instructions };
      } else if (type === 'choice') {
        const lines = rawCrit.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
        if (lines.length < 2) {
          notify('Add at least 2 options (one per line, e.g. option_id: description).');
          return;
        }
        const criteria = {};
        lines.forEach((line, i) => {
          const idx = line.indexOf(':');
          if (idx > 0) {
            criteria[line.slice(0, idx).trim().replace(/[^A-Za-z0-9_-]/g, '_')] = line.slice(idx + 1).trim();
          } else {
            criteria[line.toLowerCase().replace(/[^a-z0-9_-]+/g, '_') || `opt_${i + 1}`] = line;
          }
        });
        decisionState.questions[key] = { type: 'choice', instructions, criteria };
      } else {
        const levels = rawCrit.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
        if (levels.length < 2) {
          notify('Add at least 2 rubric levels (lowest first, one per line).');
          return;
        }
        decisionState.questions[key] = { type: 'score', instructions, criteria: levels };
      }
      document.getElementById('customQKey').value = '';
      document.getElementById('customQInstructions').value = '';
      document.getElementById('customQCriteria').value = '';
      renderDecisionQuestionList();
      notify(`Added "${key}" question.`);
    });

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showStudioError('decisionError', '');
      const btn = document.getElementById('runDecisionBtn');
      const textInput = document.getElementById('decisionInput')?.value || '';
      const caseId = document.getElementById('decisionCasePreset')?.value || '';

      if (btn) {
        btn.disabled = true;
        btn.textContent = 'Scoring with Gemini Decision 1…';
      }
      try {
        const res = await fetch('/api/gemini/decide', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            textInput,
            caseId: caseId || undefined,
            attachment: decisionState.attachment
              ? { dataBase64: decisionState.attachment.dataBase64, mimeType: decisionState.attachment.mimeType }
              : null,
            questions: decisionState.questions,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Decision evaluation failed');
        renderDecisionResults(data);
        const ansEntries = Object.entries(data.answers || {});
        const summaryParts = ansEntries.map(([k, a]) => {
          if (a.type === 'noul') return `${k}: ${Math.round(Number(a.noul || 0) * 100)}% yes`;
          if (a.type === 'choice') return `${k}: ${a.choice}`;
          if (a.type === 'score') return `${k}: ${Number(a.score || 0).toFixed(2)}`;
          return k;
        });
        window.__proofPaceLastDecision = {
          caseId: caseId || 'custom',
          model: data.model || 'gemini-decision-1',
          inputPreview: textInput.slice(0, 1000),
          verdictSummary: summaryParts.join(' · ') || 'Evaluated',
          questionCount: Math.max(1, ansEntries.length),
        };
        notify('Calibrated decision probabilities updated.');
      } catch (err) {
        showStudioError('decisionError', err instanceof Error ? err.message : String(err));
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = 'Evaluate with Gemini Decision 1';
        }
      }
    });
  }

  // =========================================================================
  // 3. ANALYZE DOCS & FILES (gemini-4-hydrogen · PDF/DOCX/XLSX/PPTX)
  // =========================================================================

  const docState = { file: null, base64: null };

  function renderDocAnalysis(data) {
    const out = document.getElementById('docResults');
    if (!out) return;

    const header = `<div class="analysis-summary"><strong>${escHtml(data.filename)}</strong>${escHtml(data.mimeType)} · ${(Number(data.sizeBytes || 0) / 1024).toFixed(1)} KB · Analyzed by ${escHtml(data.model)}</div>`;

    if (data.mode === 'qa') {
      out.innerHTML = `${header}<div class="work-card"><h4>Grounded Answer</h4><p style="white-space:pre-wrap;font-size:11px;color:var(--ink);line-height:1.55">${escHtml(data.answer || '')}</p></div>`;
      return;
    }

    if (data.mode === 'extract') {
      const s = data.structured || {};
      const tables = Array.isArray(s.tables) ? s.tables : [];
      const tableHtml = tables.length
        ? tables
            .map(
              (t) => `<div class="work-card"><h4>${escHtml(t.name || 'Extracted Table')}</h4>
                <div class="table-scroll"><table class="work-table">
                  <thead><tr>${(t.headers || []).map((h) => `<th>${escHtml(h)}</th>`).join('')}</tr></thead>
                  <tbody>${(t.rows || []).map((r) => `<tr>${(r || []).map((c) => `<td>${escHtml(c)}</td>`).join('')}</tr>`).join('')}</tbody>
                </table></div></div>`,
            )
            .join('')
        : '<div class="work-card"><p>No tabular records were found in this file.</p></div>';
      const notes = Array.isArray(s.notes) && s.notes.length
        ? `<div class="work-card"><h4>Extraction Notes</h4><ul>${s.notes.map((n) => `<li>${escHtml(n)}</li>`).join('')}</ul></div>`
        : '';
      out.innerHTML = `${header}<div class="work-card"><h4>Summary</h4><p>${escHtml(s.summary || '')}</p></div>${tableHtml}${notes}`;
      return;
    }

    // Executive Summary structured view
    const s = data.structured || {};
    const metrics = Array.isArray(s.extractedMetrics) ? s.extractedMetrics : [];
    const points = Array.isArray(s.keyPoints) ? s.keyPoints : [];
    const risks = Array.isArray(s.risksAndGaps) ? s.risksAndGaps : [];
    const actions = Array.isArray(s.recommendedActions) ? s.recommendedActions : [];

    out.innerHTML = `
      ${header}
      <div class="work-card">
        <h4>${escHtml(s.title || 'Executive Summary')}</h4>
        <p style="font-size:11px;color:var(--ink);line-height:1.5">${escHtml(s.executiveSummary || '')}</p>
      </div>
      ${
        metrics.length
          ? `<div class="doc-metric-grid">${metrics
              .map(
                (m) => `<div class="doc-metric-card"><span>${escHtml(m.label)}</span><b>${escHtml(m.value)}</b><small>${escHtml(m.context || '')}</small></div>`,
              )
              .join('')}</div>`
          : ''
      }
      ${points.length ? `<div class="work-card"><h4>Key Takeaways</h4><ul>${points.map((x) => `<li>${escHtml(x)}</li>`).join('')}</ul></div>` : ''}
      <div class="analysis-columns">
        ${risks.length ? `<div class="work-card"><h4>Risks &amp; Gaps</h4><ul>${risks.map((x) => `<li>${escHtml(x)}</li>`).join('')}</ul></div>` : ''}
        ${actions.length ? `<div class="work-card"><h4>Recommended Next Actions</h4><ul>${actions.map((x) => `<li>${escHtml(x)}</li>`).join('')}</ul></div>` : ''}
      </div>
    `;
  }

  function initDocAnalyst() {
    if (document.getElementById('docForm')?.dataset.wired) return;
    const form = document.getElementById('docForm');
    if (!form) return;
    form.dataset.wired = '1';

    const input = document.getElementById('docFileInput');
    const meta = document.getElementById('docFileMeta');
    if (input) {
      input.addEventListener('change', async () => {
        const file = input.files?.[0];
        if (!file) {
          docState.file = null;
          docState.base64 = null;
          if (meta) meta.textContent = 'Supports PDF (.pdf), Word (.docx), Excel (.xlsx), PowerPoint (.pptx), CSV, JSON, TXT, MD.';
          return;
        }
        docState.file = file;
        docState.base64 = await readFileAsBase64(file);
        if (meta) meta.textContent = `Ready: ${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
      });
    }

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showStudioError('docError', '');
      if (!docState.file || !docState.base64) {
        showStudioError('docError', 'Choose a PDF, Word (.docx), Excel (.xlsx), or PowerPoint (.pptx) file first.');
        return;
      }
      const btn = document.getElementById('analyzeDocBtn');
      const mode = document.getElementById('docMode')?.value || 'summary';
      const question = document.getElementById('docQuestion')?.value || '';

      if (btn) {
        btn.disabled = true;
        btn.textContent = 'Analyzing with Gemini 4 Hydrogen…';
      }
      try {
        const res = await fetch('/api/gemini/analyze-doc', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            filename: docState.file.name,
            mimeType: docState.file.type || undefined,
            dataBase64: docState.base64,
            mode,
            question,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Document analysis failed');
        renderDocAnalysis(data);
        notify(`Finished analyzing ${docState.file.name}.`);
      } catch (err) {
        showStudioError('docError', err instanceof Error ? err.message : String(err));
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = 'Analyze document';
        }
      }
    });
  }

  // =========================================================================
  // 4. SMART SEARCH & MATCH (gemini-embedding-2 + Cosine Similarity)
  // =========================================================================

  const searchState = { media: null };

  function initSmartSearch() {
    if (document.getElementById('embedSearchForm')?.dataset.wired) return;
    const form = document.getElementById('embedSearchForm');
    if (!form) return;
    form.dataset.wired = '1';

    const corpusSel = document.getElementById('embedCorpus');
    const customBox = document.getElementById('customCandidatesWrap');
    corpusSel?.addEventListener('change', () => {
      if (customBox) customBox.hidden = corpusSel.value !== 'custom';
    });

    const mediaInput = document.getElementById('embedQueryMedia');
    const mediaMeta = document.getElementById('embedMediaMeta');
    mediaInput?.addEventListener('change', async () => {
      const file = mediaInput.files?.[0];
      if (!file) {
        searchState.media = null;
        if (mediaMeta) mediaMeta.textContent = 'Optional: upload an image or audio clip to match semantically.';
        return;
      }
      searchState.media = {
        base64: await readFileAsBase64(file),
        mimeType: file.type || 'image/png',
        name: file.name,
      };
      if (mediaMeta) mediaMeta.textContent = `Attached query media: ${file.name} (${searchState.media.mimeType})`;
    });

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showStudioError('searchError', '');
      const btn = document.getElementById('runEmbedSearchBtn');
      const corpus = corpusSel?.value || 'creatives';
      const queryText = document.getElementById('embedQueryText')?.value || '';
      const customRaw = document.getElementById('embedCustomCandidates')?.value || '';

      let customItems;
      if (corpus === 'custom') {
        customItems = customRaw
          .split(/\r?\n/)
          .map((l) => l.trim())
          .filter(Boolean)
          .map((line, i) => ({ id: `custom_${i + 1}`, title: `Candidate #${i + 1}`, text: line }));
      }

      if (btn) {
        btn.disabled = true;
        btn.textContent = 'Computing embeddings…';
      }
      try {
        const res = await fetch('/api/gemini/embed-search', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            corpus,
            queryText,
            queryMediaBase64: searchState.media?.base64,
            queryMediaMimeType: searchState.media?.mimeType,
            customItems,
            topK: 10,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Semantic search failed');

        const host = document.getElementById('embedResults');
        if (!host) return;
        const matches = Array.isArray(data.matches) ? data.matches : [];
        if (!matches.length) {
          host.innerHTML = '<div class="worklist-empty">No matching records found.</div>';
          return;
        }
        host.innerHTML = `
          <div class="review-note">Ranked ${data.totalEvaluated} records with <code>${escHtml(data.model)}</code> (${data.queryDimensions}-d vectors · ${data.cachedCount} cached).</div>
          <div class="match-list">
            ${matches
              .map((m) => {
                const openCaseBtn =
                  corpus === 'cases' && m.meta?.case_id
                    ? `<button type="button" class="watch-workroom-btn" onclick="openCase('${escHtml(m.meta.case_id)}')">Open case →</button>`
                    : '';
                return `<div class="match-card">
                  <div class="match-card-top">
                    <div>
                      <strong style="font-size:11px">${escHtml(m.title)}</strong>
                      <div style="font-size:9px;color:var(--muted)">${escHtml(m.subtitle || '')}</div>
                    </div>
                    <div style="display:flex;align-items:center;gap:8px">
                      ${openCaseBtn}
                      <span class="match-score">${Number(m.matchPct || 0).toFixed(1)}% · cos ${Number(m.similarity || 0).toFixed(4)}</span>
                    </div>
                  </div>
                  <div class="prob-bar-track"><div class="prob-bar-fill" style="width:${Math.max(2, Math.min(100, Number(m.matchPct || 0)))}%"></div></div>
                  <p class="match-snippet">${escHtml(String(m.text || '').slice(0, 320))}</p>
                </div>`;
              })
              .join('')}
          </div>
        `;
        notify(`Found top ${matches.length} semantic matches.`);
      } catch (err) {
        showStudioError('searchError', err instanceof Error ? err.message : String(err));
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = 'Search & rank by similarity';
        }
      }
    });
  }

  // =========================================================================
  // 5. MULTI-TURN GEMINI CHATBOT (SSE Streaming)
  // =========================================================================

  const PERSONAS = {
    strategist:
      'You are the Proof & Pace Campaign Decision Strategist. Advise marketers on budget allocation, cost-per-outcome trade-offs, creative testing, and return-rate guardrails using disciplined, evidence-first reasoning.',
    auditor:
      'You are a strict Guardrail & Statistical Auditor. Scrutinize sample sizes, 95% Wilson confidence intervals, attribution windows, and eligibility caps. Flag unconfirmed or immature data before approving any spend.',
    creative:
      'You are a Performance Creative Brief Architect. Turn campaign data and guardrail constraints into clear messaging angles, visual hierarchies, and testable ad variants without inventing unsupported claims.',
    custom: '',
  };

  const chatState = {
    history: [],
    streaming: false,
  };

  function renderChatThread() {
    const thread = document.getElementById('geminiChatThread');
    if (!thread) return;
    if (!chatState.history.length) {
      thread.innerHTML = `
        <div class="empty" style="min-height:260px">
          <div>
            <b>Start a conversation with Gemini</b>
            Ask about campaign budget trade-offs, Wilson confidence intervals, creative testing, or upload-driven strategy. Conversation history is preserved across turns.
          </div>
        </div>`;
      return;
    }
    thread.replaceChildren();
    chatState.history.forEach((turn) => {
      const bubble = document.createElement('div');
      bubble.className = `chat-msg ${turn.role}`;
      const meta = document.createElement('div');
      meta.className = 'chat-msg-meta';
      meta.innerHTML = `<span>${turn.role === 'user' ? 'You' : escHtml(turn.model || 'Gemini')}</span><span>${escHtml(turn.time || '')}</span>`;
      const body = document.createElement('div');
      body.textContent = turn.text;
      bubble.append(meta, body);
      thread.appendChild(bubble);
    });
    thread.scrollTop = thread.scrollHeight;
  }

  async function sendChatMessage(rawMessage) {
    const message = (rawMessage || '').trim();
    if (!message || chatState.streaming) return;
    showStudioError('chatError', '');

    const model = document.getElementById('chatModelSelect')?.value || 'gemini-4-hydrogen';
    const systemInstruction = document.getElementById('chatSystemPrompt')?.value || PERSONAS.strategist;
    const includePortfolioContext = Boolean(document.getElementById('chatIncludePortfolio')?.checked);
    const inputEl = document.getElementById('chatInput');
    const sendBtn = document.getElementById('chatSendBtn');

    const historyForApi = chatState.history.map((t) => ({ role: t.role, text: t.text }));
    const nowTime = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

    chatState.history.push({ role: 'user', text: message, time: nowTime });
    const assistantTurn = { role: 'model', text: '…', model, time: nowTime };
    chatState.history.push(assistantTurn);
    if (inputEl) inputEl.value = '';
    chatState.streaming = true;
    if (sendBtn) sendBtn.disabled = true;
    renderChatThread();

    try {
      const response = await fetch('/api/gemini/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model,
          systemInstruction,
          history: historyForApi,
          message,
          includePortfolioContext,
        }),
      });

      if (!response.ok || !response.body) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.error || `HTTP ${response.status}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let acc = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() || '';
        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith('data:')) continue;
          const jsonStr = trimmed.slice(5).trim();
          if (!jsonStr) continue;
          let evt;
          try {
            evt = JSON.parse(jsonStr);
          } catch {
            continue;
          }
          if (evt.error) {
            throw new Error(evt.error);
          }
          if (evt.delta) {
            acc += evt.delta;
            assistantTurn.text = acc;
            renderChatThread();
          }
        }
      }

      if (!acc.trim()) {
        throw new Error('Gemini returned an empty reply.');
      }
      window.__proofPaceLastChatTurn = {
        model,
        persona: document.getElementById('chatPersonaSelect')?.value || 'strategist',
        prompt: message,
        response: acc,
      };
    } catch (err) {
      // Remove empty placeholder assistant turn on failure
      if (assistantTurn.text === '…') {
        chatState.history.pop();
        renderChatThread();
      }
      showStudioError('chatError', err instanceof Error ? err.message : String(err));
    } finally {
      chatState.streaming = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  function initGeminiChat() {
    if (document.getElementById('chatForm')?.dataset.wired) return;
    const form = document.getElementById('chatForm');
    if (!form) return;
    form.dataset.wired = '1';

    const personaSel = document.getElementById('chatPersonaSelect');
    const sysPrompt = document.getElementById('chatSystemPrompt');
    if (sysPrompt && !sysPrompt.value.trim()) {
      sysPrompt.value = PERSONAS.strategist;
    }

    personaSel?.addEventListener('change', () => {
      const key = personaSel.value;
      if (key !== 'custom' && PERSONAS[key] && sysPrompt) {
        sysPrompt.value = PERSONAS[key];
      }
    });

    document.getElementById('chatClearBtn')?.addEventListener('click', () => {
      chatState.history = [];
      showStudioError('chatError', '');
      renderChatThread();
      notify('Conversation cleared.');
    });

    document.querySelectorAll('[data-chat-starter]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const prompt = chip.getAttribute('data-chat-starter') || '';
        void sendChatMessage(prompt);
      });
    });

    const chatInput = document.getElementById('chatInput');
    chatInput?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey) {
        ev.preventDefault();
        void sendChatMessage(chatInput.value);
      }
    });

    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      void sendChatMessage(chatInput?.value || '');
    });

    renderChatThread();
  }

  window.initGeminiStudioPage = function (name) {
    if (name === 'layers') initLayersStudio();
    if (name === 'decide') initDecisionEngine();
    if (name === 'docs') initDocAnalyst();
    if (name === 'search') initSmartSearch();
    if (name === 'chat') initGeminiChat();
  };

  // =========================================================================
  // 6. INTERACTIVE MOTION: CURSOR SPOTLIGHT & KPI COUNT-UP
  // =========================================================================
  function initMotionPolish() {
    const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduced) return;

    // 1. Cursor-tracked emerald spotlight across .kpi and .mode-card surfaces
    let rafId = 0;
    let lastEvent = null;
    document.addEventListener(
      'pointermove',
      (ev) => {
        lastEvent = ev;
        if (rafId) return;
        rafId = window.requestAnimationFrame(() => {
          rafId = 0;
          if (!lastEvent) return;
          const target =
            lastEvent.target instanceof Element
              ? lastEvent.target.closest('.kpi, .mode-card, .auth-widget, .auth-card')
              : null;
          if (!target) return;
          const rect = target.getBoundingClientRect();
          target.style.setProperty('--mx', `${Math.round(lastEvent.clientX - rect.left)}px`);
          target.style.setProperty('--my', `${Math.round(lastEvent.clientY - rect.top)}px`);
        });
      },
      { passive: true },
    );

    // 2. Smooth staggered quartic ease-out count-up for Overview KPIs & budget split
    const METRIC_RE = /^([^0-9\-+]*?)([-+]?\d[\d,]*(?:\.\d+)?)(.*)$/;

    function parseFormattedMetric(rawInput) {
      const raw = String(rawInput ?? '').trim();
      if (!raw || raw === '—' || raw === '-') return null;
      const match = raw.match(METRIC_RE);
      if (!match) return null;
      const [, prefix, numPart, suffix] = match;
      const normalized = numPart.replace(/,/g, '');
      const value = Number(normalized);
      if (!Number.isFinite(value)) return null;
      const dotIdx = normalized.indexOf('.');
      const decimals = dotIdx >= 0 ? normalized.length - dotIdx - 1 : 0;
      const useGrouping = numPart.includes(',') || Math.abs(value) >= 1000;
      return { raw, prefix, value, decimals, useGrouping, suffix };
    }

    function easeOutQuart(progress) {
      const t = Math.max(0, Math.min(1, Number.isFinite(progress) ? progress : 0));
      return 1 - Math.pow(1 - t, 4);
    }

    function interpolateMetric(target, progress, fromValue = 0) {
      const t = Math.max(0, Math.min(1, Number.isFinite(progress) ? progress : 0));
      if (t >= 1) return target.raw;
      const eased = easeOutQuart(t);
      const current = fromValue + (target.value - fromValue) * eased;
      const rounded =
        target.decimals > 0 ? Number(current.toFixed(target.decimals)) : Math.round(current);
      const formattedNum = rounded.toLocaleString('en-US', {
        useGrouping: target.useGrouping,
        minimumFractionDigits: target.decimals,
        maximumFractionDigits: target.decimals,
      });
      return `${target.prefix}${formattedNum}${target.suffix}`;
    }

    const overviewSpecs = [
      { id: 'sCases', delay: 0, duration: 900 },
      { id: 'sPlans', delay: 85, duration: 900 },
      { id: 'sAlloc', delay: 170, duration: 1050 },
      { id: 'sHeld', delay: 255, duration: 1050 },
      { id: 'allocShare', delay: 150, duration: 980, syncDonut: true },
      { id: 'legendAlloc', delay: 190, duration: 980 },
      { id: 'legendHeld', delay: 245, duration: 980 },
      { id: 'legendBudget', delay: 300, duration: 1050 },
    ];

    const counterEntries = new Map();
    const donutEl = document.getElementById('donut');

    function isOverviewVisible() {
      if (document.body.classList.contains('auth-gate-open')) return false;
      const overview = document.getElementById('overview');
      return Boolean(overview && overview.classList.contains('active'));
    }

    function setElText(entry, text) {
      entry.lastFrameText = text;
      entry.el.textContent = text;
      if (entry.observer) {
        entry.observer.takeRecords();
      }
    }

    function cancelEntryAnim(entry) {
      if (entry.rafId) {
        window.cancelAnimationFrame(entry.rafId);
        entry.rafId = 0;
      }
      if (entry.delayTimer) {
        window.clearTimeout(entry.delayTimer);
        entry.delayTimer = 0;
      }
      if (entry.settleTimer) {
        window.clearTimeout(entry.settleTimer);
        entry.settleTimer = 0;
      }
      entry.animating = false;
      entry.el.classList.remove('is-counting');
    }

    function runCounterAnimation(entry, { fromValue, delay, duration }) {
      const target = entry.target;
      if (!target) return;

      cancelEntryAnim(entry);

      const prefersReduced =
        window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (prefersReduced || target.value === fromValue) {
        setElText(entry, target.raw);
        if (entry.syncDonut && donutEl) {
          donutEl.style.setProperty('--portion', `${target.value}%`);
        }
        entry.currentValue = target.value;
        entry.settledValue = target.value;
        entry.settledRaw = target.raw;
        entry.played = true;
        return;
      }

      entry.animating = true;
      entry.played = true;
      entry.animTargetRaw = target.raw;
      entry.currentValue = fromValue;
      entry.el.classList.remove('is-settled');
      entry.el.classList.add('is-counting');

      // Show starting value immediately so digits begin cleanly at zero on reveal
      setElText(entry, interpolateMetric(target, 0, fromValue));
      if (entry.syncDonut && donutEl) {
        donutEl.style.setProperty('--portion', `${fromValue}%`);
      }

      const begin = () => {
        entry.delayTimer = 0;
        const startTime = performance.now();
        const tick = (now) => {
          const t = Math.min(1, (now - startTime) / duration);
          const eased = easeOutQuart(t);
          const curVal = fromValue + (target.value - fromValue) * eased;
          entry.currentValue = curVal;

          setElText(entry, interpolateMetric(target, t, fromValue));
          if (entry.syncDonut && donutEl) {
            donutEl.style.setProperty('--portion', `${curVal.toFixed(2)}%`);
          }

          if (t < 1) {
            entry.rafId = window.requestAnimationFrame(tick);
          } else {
            entry.rafId = 0;
            entry.animating = false;
            entry.currentValue = target.value;
            entry.settledValue = target.value;
            entry.settledRaw = target.raw;
            setElText(entry, target.raw);
            if (entry.syncDonut && donutEl) {
              donutEl.style.setProperty('--portion', `${target.value}%`);
            }
            entry.el.classList.remove('is-counting');
            entry.el.classList.add('is-settled');
            entry.settleTimer = window.setTimeout(() => {
              entry.el.classList.remove('is-settled');
              entry.settleTimer = 0;
            }, 380);
          }
        };
        entry.rafId = window.requestAnimationFrame(tick);
      };

      if (delay > 0) {
        entry.delayTimer = window.setTimeout(begin, delay);
      } else {
        begin();
      }
    }

    function handleMetricObserved(entry) {
      const raw = (entry.el.textContent || '').trim();
      if (raw === entry.lastFrameText) return;
      const parsed = parseFormattedMetric(raw);
      if (!parsed) return;

      // Ignore 7s poll rewriting the exact same target while animation is in flight
      if (entry.animating && parsed.raw === entry.animTargetRaw) {
        if (entry.lastFrameText && entry.el.textContent !== entry.lastFrameText) {
          setElText(entry, entry.lastFrameText);
        }
        return;
      }

      // Ignore 7s poll rewriting an already-settled unchanged figure
      if (entry.played && !entry.animating && parsed.raw === entry.settledRaw) {
        return;
      }

      const prevValue = entry.played ? entry.currentValue : 0;
      const firstRun = !entry.played;
      entry.target = parsed;

      if (!isOverviewVisible()) {
        // Hold off until the auth gate closes or Portfolio becomes active
        return;
      }

      runCounterAnimation(entry, {
        fromValue: firstRun ? 0 : prevValue,
        delay: firstRun ? entry.delay : 0,
        duration: firstRun ? entry.duration : 680,
      });
    }

    function playPendingOverviewCounters({ forceReplay = false } = {}) {
      if (!isOverviewVisible()) return;
      counterEntries.forEach((entry) => {
        if (!entry.target) {
          const parsed = parseFormattedMetric(entry.el.textContent || '');
          if (parsed) entry.target = parsed;
        }
        if (!entry.target) return;
        if (forceReplay || !entry.played) {
          runCounterAnimation(entry, {
            fromValue: 0,
            delay: entry.delay,
            duration: entry.duration,
          });
        }
      });
    }

    overviewSpecs.forEach((spec) => {
      const el = document.getElementById(spec.id);
      if (!el) return;
      const entry = {
        el,
        delay: spec.delay,
        duration: spec.duration,
        syncDonut: Boolean(spec.syncDonut),
        target: null,
        played: false,
        animating: false,
        animTargetRaw: '',
        settledRaw: '',
        settledValue: 0,
        currentValue: 0,
        lastFrameText: '',
        observer: null,
        rafId: 0,
        delayTimer: 0,
        settleTimer: 0,
      };
      counterEntries.set(spec.id, entry);

      const obs = new MutationObserver(() => handleMetricObserved(entry));
      entry.observer = obs;
      obs.observe(el, { childList: true, characterData: true, subtree: true });

      if (/\d/.test(el.textContent || '')) {
        handleMetricObserved(entry);
      }
    });

    // Trigger staggered count-up the moment the user dismisses or completes auth
    window.addEventListener('proofpace:workspace-visible', () => {
      window.requestAnimationFrame(() => playPendingOverviewCounters({ forceReplay: false }));
    });

    // Also watch body class & overview active class so any route reveal animates cleanly
    let wasOverviewVisible = isOverviewVisible();
    const visibilityObserver = new MutationObserver(() => {
      const nowVisible = isOverviewVisible();
      if (nowVisible && !wasOverviewVisible) {
        window.requestAnimationFrame(() => playPendingOverviewCounters({ forceReplay: false }));
      }
      wasOverviewVisible = nowVisible;
    });
    visibilityObserver.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    const overviewPageEl = document.getElementById('overview');
    if (overviewPageEl) {
      visibilityObserver.observe(overviewPageEl, { attributes: true, attributeFilter: ['class'] });
    }

    window.__proofPaceReplayOverviewKpis = () => playPendingOverviewCounters({ forceReplay: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initMotionPolish);
  } else {
    initMotionPolish();
  }
})();
