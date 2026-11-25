"use strict";

const CARD_PAGE_SIZE = 12;

function inventoryCardGroups(endpoints, observedOnly) {
  const groups = new Map();
  for (const endpoint of endpoints.values()) {
    if (observedOnly && !endpoint.observations) continue;
    const canonical = endpoint.canonical.split("/").slice(1, 3).join("/");
    const path = endpoint.path.startsWith("/")
      ? "/" + endpoint.path.split("/").slice(1, 3).join("/")
      : endpoint.path;
    const id = JSON.stringify([endpoint.origin, canonical]);
    if (!groups.has(id)) groups.set(id, {
      id, label:path, path:null, origin:endpoint.origin,
      actions:[{id, kind:"HTTP", requests:[]}],
    });
    const group = groups.get(id);
    if (endpoint.label && endpoint.canonical === "/" + canonical) group.label = endpoint.label + " · " + path;
    group.actions[0].requests.push({
      id:endpoint.id, endpoint_id:endpoint.id, origin:endpoint.origin, path:endpoint.path,
      method:endpoint.method, label:endpoint.label, observations:endpoint.observations,
    });
  }
  return [...groups.values()];
}

function cardApiKey(request) {
  return request.endpoint_id == null ? "request:" + request.id : "api:" + request.endpoint_id;
}

function cardApiLabel(request) {
  return (request.method || "?") + " " + request.path;
}

class CardMapView {
  constructor(viewport, onPick, onConnection) {
    this.viewport = viewport;
    this.scroll = viewport.querySelector(".card-scroll");
    this.stage = viewport.querySelector(".card-stage");
    this.canvas = viewport.querySelector("canvas");
    this.target = viewport.querySelector(".card-target");
    this.onPick = onPick;
    this.onConnection = onConnection;
    this.reset();
    this.scroll.addEventListener("scroll", () => this.queueArrows());
    new ResizeObserver(() => this.queueArrows()).observe(viewport);
    viewport.addEventListener("pointerdown", event => this.startDrag(event));
    viewport.addEventListener("pointermove", event => this.movePointer(event));
    viewport.addEventListener("lostpointercapture", () => { this.drag = null; });
    viewport.addEventListener("pointerleave", () => { viewport.dataset.arrow = "false"; });
    viewport.addEventListener("click", event => {
      if (event.target.closest("button") || this.dragged) return;
      const item = this.connectionAt(event);
      if (item) this.selectConnection(item);
    });
  }

  reset() {
    this.scope = "";
    this.signature = "";
    this.groups = [];
    this.moves = [];
    this.selection = null;
    this.connection = null;
    this.query = "";
    this.zoom = 1;
    this.limits = new Map();
    this.newIds = new Set();
    this.byApi = new Map();
    this.groupHeads = new Map();
    this.actionHeads = new Map();
    this.hits = [];
    this.stage.replaceChildren();
    this.target.hidden = true;
    this.stage.style.zoom = "1";
    el("card-zoom").textContent = "100%";
  }

  update(scope, groups, moves, newIds) {
    const signature = JSON.stringify([scope, groups, moves, [...newIds]]);
    if (signature === this.signature) return;
    if (this.scope !== scope) {
      this.selection = null;
      this.connection = null;
      this.limits.clear();
    }
    this.scope = scope;
    this.signature = signature;
    this.groups = groups;
    this.moves = moves;
    this.newIds = newIds;
    this.byApi = new Map();
    for (const group of groups) {
      for (const action of group.actions) {
        for (const request of action.requests) {
          const key = cardApiKey(request);
          if (!this.byApi.has(key)) this.byApi.set(key, []);
          this.byApi.get(key).push({group, action, request});
        }
      }
    }
    this.render();
  }

  search(text, selectExact = false) {
    const query = text.trim().toLowerCase().replace(/\s+/g, " ");
    if (query === this.query) return;
    this.query = query;
    if (selectExact && query) {
      const exactKeys = [...this.byApi.entries()].filter(([, items]) =>
        cardApiLabel(items[0].request).toLowerCase() === query);
      if (exactKeys.length === 1) {
        const [key, items] = exactKeys[0];
        this.pick("api", key, items[0]);
        return;
      }
    }
    this.render();
  }

  matches() {
    const all = [...this.byApi.values()].flat();
    if (!this.query) return new Set();
    const exact = all.filter(item => cardApiLabel(item.request).toLowerCase() === this.query);
    if (exact.length) return new Set(exact.map(item => item.request));
    const terms = this.query.split(" ");
    return new Set(all.filter(({group, action, request}) => {
      const text = [group.label, group.path, group.origin, action.label, cardApiLabel(request), request.label]
        .filter(Boolean).join(" ").toLowerCase();
      return terms.every(term => text.includes(term));
    }).map(item => item.request));
  }

  page(items, key, priority, parent, render) {
    const size = this.limits.get(key) || CARD_PAGE_SIZE;
    const extra = new Set(items.slice(size).filter(priority).slice(0, CARD_PAGE_SIZE));
    let drawn = 0;
    for (const [index, item] of items.entries()) {
      if (index >= size && !extra.has(item)) continue;
      render(item);
      drawn++;
    }
    if (drawn < items.length) {
      const more = add(parent, "button", "더 보기 · " + (items.length - drawn) + "개");
      more.className = "card-more";
      more.onclick = () => {
        this.limits.set(key, size + CARD_PAGE_SIZE);
        this.render();
      };
    }
  }

  render() {
    const position = [this.scroll.scrollLeft, this.scroll.scrollTop];
    const focused = this.stage.contains(document.activeElement) ? document.activeElement.dataset.cardFocus : null;
    const matches = this.matches();
    const selected = this.selection;
    const matchAction = action => action.requests.some(request => matches.has(request));
    const relatedAction = (group, action) => selected && (
      selected.kind === "group" && selected.id === group.id ||
      selected.kind === "action" && selected.id === action.id ||
      selected.kind === "api" && action.requests.some(request => cardApiKey(request) === selected.id)
    );
    const keepGroup = group => selected?.id === group.id ||
      group.actions.some(action => matchAction(action) || relatedAction(group, action));
    this.groupHeads.clear();
    this.actionHeads.clear();
    this.stage.replaceChildren();
    this.stage.classList.toggle("has-moves", this.moves.length > 0);
    el("card-search-status").textContent = this.query ?
      (matches.size ? matches.size + "곳 일치" : "일치하는 경로 없음") : "";
    if (!this.groups.length) add(this.stage, "p", "현재 범위에 관찰한 요청이 없습니다.");
    this.page(this.groups, "groups", keepGroup, this.stage, group => {
      const box = add(this.stage, "section");
      box.className = "card-group";
      const related = selected?.id === group.id || group.actions.some(action => relatedAction(group, action));
      const head = this.button(box, "card-group-head", selected?.id === group.id, related,
        group.actions.some(matchAction), () => this.pick("group", group.id, {group}));
      head.dataset.cardFocus = "group:" + group.id;
      add(head, "strong", group.label);
      const requests = group.actions.reduce((count, action) => count + action.requests.length, 0);
      const additions = group.actions.reduce((count, action) => count +
        action.requests.filter(request => this.newIds.has(request.endpoint_id)).length, 0);
      add(head, "small", [group.path, group.origin, requests + "개 요청", additions ? "신규 " + additions + "개" : ""]
        .filter(Boolean).join(" · "));
      this.groupHeads.set(group.id, head);
      const body = add(box, "div");
      body.className = "card-body" + (group.actions.some(action => action.label) ? " has-actions" : "");
      this.page(group.actions, "actions:" + group.id,
        action => matchAction(action) || relatedAction(group, action), body, action => {
        const card = add(body, "article");
        card.className = "card-flow";
        card.dataset.related = String(Boolean(relatedAction(group, action)));
        if (action.label) {
          const button = this.button(card, "card-action", selected?.id === action.id,
            relatedAction(group, action), matchAction(action), () => this.pick("action", action.id, {group, action}));
          button.dataset.cardFocus = "action:" + action.id;
          button.textContent = action.label;
          this.actionHeads.set(action.id, button);
        }
        if (!action.requests.length) add(card, "p", "연결된 요청 미확인").className = "muted";
        this.page(action.requests, "requests:" + action.id, request =>
          matches.has(request) || cardApiKey(request) === selected?.id, card, request => {
          const key = cardApiKey(request);
          const active = selected?.id === key;
          const button = this.button(card, "card-api", active,
            active || selected?.id === action.id || selected?.id === group.id,
            matches.has(request), () => this.pick("api", key, {group, action, request}));
          button.dataset.endpoint = request.endpoint_id ?? "";
          button.dataset.path = request.path;
          button.dataset.cardFocus = "request:" + request.id;
          add(button, "span", request.method || "?").className = "method";
          add(button, "code", request.path);
          if (this.newIds.has(request.endpoint_id)) add(button, "small", "신규").className = "card-badge card-new";
          const uses = new Set(this.byApi.get(key).map(item => item.action.id)).size;
          if (uses > 1) add(button, "small", "공통 " + uses + "곳").className = "card-badge";
          const status = request.observations == null ? stateLabels[request.state]
            : request.observations ? "관찰 " + request.observations + "건" : "현재 원본 없음";
          const caption = [request.label, status]
            .filter(Boolean).join(" · ");
          if (caption) add(button, "small", caption).className = "card-meta";
        });
      });
      const moves = this.moves.filter(move => move.from === group.id);
      if (moves.length) {
        const links = add(box, "div");
        links.className = "card-moves";
        this.page(moves, "moves:" + group.id, () => false, links, move => {
          const target = this.groups.find(item => item.id === move.to);
          const link = add(links, "button", "→ " + (target?.path || target?.label || "화면 이동"));
          link.className = "card-move";
          link.onclick = () => this.selectConnection({kind:"move", move});
        });
      }
    });
    [this.scroll.scrollLeft, this.scroll.scrollTop] = position;
    if (focused) [...this.stage.querySelectorAll("[data-card-focus]")]
      .find(button => button.dataset.cardFocus === focused)?.focus({preventScroll:true});
    this.queueArrows();
  }

  button(parent, className, selected, related, matched, click) {
    const button = add(parent, "button");
    button.type = "button";
    button.className = className;
    button.setAttribute("aria-pressed", String(Boolean(selected)));
    button.dataset.related = String(Boolean(related));
    button.dataset.search = String(Boolean(matched));
    button.onclick = click;
    return button;
  }

  pick(kind, id, item) {
    this.selection = {kind, id};
    this.connection = null;
    this.render();
    this.onPick(kind, item);
  }

  openEndpoint(id) {
    const key = "api:" + id;
    const data = this.byApi.get(key)?.[0];
    if (!data) return false;
    this.pick("api", key, data);
    return true;
  }

  clearSelection() {
    if (!this.selection && !this.connection) return;
    this.selection = this.connection = null;
    this.render();
  }

  selectConnection(connection) {
    this.connection = connection;
    this.queueArrows();
    this.onConnection(connection);
  }

  setZoom(next, fit = false) {
    const scale = Math.min(1.65, Math.max(.6, next));
    const x = this.scroll.clientWidth / 2, y = this.scroll.clientHeight / 2;
    const center = fit ? [0, 0] : [
      (this.scroll.scrollLeft + x) * scale / this.zoom - x,
      (this.scroll.scrollTop + y) * scale / this.zoom - y,
    ];
    this.zoom = scale;
    this.stage.style.zoom = String(scale);
    [this.scroll.scrollLeft, this.scroll.scrollTop] = center;
    el("card-zoom").textContent = Math.round(scale * 100) + "%";
    this.queueArrows();
  }

  queueArrows() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = null;
      if (!this.viewport.hidden) this.drawArrows();
    });
  }

  drawArrows() {
    const bounds = this.canvas.getBoundingClientRect();
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.round(bounds.width * ratio), height = Math.round(bounds.height * ratio);
    if (this.canvas.width !== width || this.canvas.height !== height) {
      this.canvas.width = width;
      this.canvas.height = height;
    }
    const ctx = this.canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, bounds.width, bounds.height);
    this.hits = [];
    const relative = node => {
      const box = node.getBoundingClientRect();
      return {x:box.left - bounds.left, y:box.top - bounds.top, w:box.width, h:box.height};
    };
    const arrow = (points, item, dashed) => {
      this.hits.push({points, item});
      ctx.strokeStyle = ctx.fillStyle = dashed ? "#176f67" : "#456b91";
      const id = item.move?.id || item.request.id;
      const chosen = this.connection?.move?.id || this.connection?.request?.id;
      ctx.lineWidth = id === chosen ? 3 : 2;
      ctx.lineJoin = "round";
      ctx.setLineDash(dashed ? [5, 4] : []);
      ctx.beginPath();
      ctx.moveTo(...points[0]);
      for (const point of points.slice(1)) ctx.lineTo(...point);
      ctx.stroke();
      const [x, y] = points.at(-1), previous = points.at(-2);
      const angle = Math.atan2(y - previous[1], x - previous[0]);
      ctx.beginPath();
      ctx.moveTo(x, y);
      for (const side of [-1, 1]) ctx.lineTo(x - 8 * Math.cos(angle + side * .5), y - 8 * Math.sin(angle + side * .5));
      ctx.fill();
    };

    const directed = new Set();
    for (const move of this.moves) {
      const from = this.groupHeads.get(move.from), to = this.groupHeads.get(move.to);
      const key = JSON.stringify([move.from, move.to]);
      if (!from || !to || directed.has(key)) continue;
      directed.add(key);
      const a = relative(from), b = relative(to);
      const start = a.x + a.w / 2, end = b.x + b.w / 2;
      if (Math.abs(a.y - b.y) < 8) {
        const rail = a.y - (start < end ? 14 : 25);
        arrow([[start, a.y - 1], [start, rail], [end, rail], [end, b.y - 2]], {kind:"move", move}, false);
      } else {
        const rail = Math.max(3, Math.min(a.x, b.x) - 7);
        arrow([[a.x - 1, a.y + a.h / 2], [rail, a.y + a.h / 2],
          [rail, b.y + b.h / 2], [b.x - 2, b.y + b.h / 2]], {kind:"move", move}, false);
      }
    }

    const related = (this.byApi.get(this.selection?.id) || [])
      .filter(item => item.action.kind === "CLICK" && this.actionHeads.has(item.action.id));
    this.target.hidden = !related.length;
    if (!related.length) return;
    const title = cardApiLabel(related[0].request);
    if (this.target.dataset.path !== title) {
      this.target.dataset.path = title;
      this.target.replaceChildren();
      add(this.target, "small", "선택한 API");
      add(this.target, "code", title);
    }
    const target = relative(this.target);
    for (const [index, item] of related.slice(0, CARD_PAGE_SIZE).entries()) {
      const action = relative(this.actionHeads.get(item.action.id));
      const group = relative(this.groupHeads.get(item.group.id));
      const rail = group.x - 7;
      const y = action.y + action.h / 2;
      const track = target.y - 9 - (index % 4) * 5;
      const end = target.x + target.w / 2 + (index % 4 - 1.5) * 13;
      arrow([[action.x - 1, y], [rail, y], [rail, track], [end, track], [end, target.y - 2]],
        {kind:"request", ...item}, true);
    }
  }

  connectionAt(event) {
    const bounds = this.canvas.getBoundingClientRect();
    const x = event.clientX - bounds.left, y = event.clientY - bounds.top;
    let nearest = 7, found;
    for (const {points, item} of this.hits) {
      for (let index = 1; index < points.length; index++) {
        const [a, b] = points[index - 1];
        const dx = points[index][0] - a, dy = points[index][1] - b;
        const t = Math.max(0, Math.min(1, ((x - a) * dx + (y - b) * dy) / (dx * dx + dy * dy || 1)));
        const distance = Math.hypot(x - a - dx * t, y - b - dy * t);
        if (distance < nearest) { nearest = distance; found = item; }
      }
    }
    return found;
  }

  startDrag(event) {
    this.dragged = false;
    if (event.pointerType !== "mouse" || event.button !== 0 || event.target.closest("button") || this.connectionAt(event)) return;
    this.drag = {id:event.pointerId, x:event.clientX, y:event.clientY, left:this.scroll.scrollLeft, top:this.scroll.scrollTop};
    this.viewport.setPointerCapture(event.pointerId);
  }

  movePointer(event) {
    if (this.drag?.id !== event.pointerId) {
      this.viewport.dataset.arrow = String(Boolean(!event.target.closest("button") && this.connectionAt(event)));
      return;
    }
    const dx = event.clientX - this.drag.x, dy = event.clientY - this.drag.y;
    if (Math.hypot(dx, dy) > 4) this.dragged = true;
    if (!this.dragged) return;
    this.scroll.scrollLeft = this.drag.left - dx;
    this.scroll.scrollTop = this.drag.top - dy;
  }
}
