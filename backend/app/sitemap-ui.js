"use strict";

const SITEMAP_DRAW_LIMIT = 16;
const SITEMAP_INITIAL_NODES = 120;
const SITEMAP_LIST_LIMIT = 50;

function sitemapGraphId(item) {
  return item.key ? "PATH_GROUP:" + item.key : "ENDPOINT:" + item.id;
}

function sitemapEndpointNode(item, level) {
  const label = (item.label ? item.label + " · " : "") + item.method + " " + item.path;
  return {
    id:sitemapGraphId(item), kind:item.reference_key ? "PATH_CANDIDATE" : "ENDPOINT", label, level,
    caption:item.reference_key ? label + "\nJS 참조" : label,
    facts:{endpoint_id:item.id, origin:item.origin},
  };
}

class SitemapView {
  constructor(panel, selectGroup, selectEndpoint, loadBranch) {
    this.panel = panel;
    this.onGroup = selectGroup;
    this.onEndpoint = selectEndpoint;
    this.onMore = loadBranch;
    this.reset();
  }

  reset() {
    this.origins = [];
    this.groups = new Map();
    this.endpoints = new Map();
    this.expanded = new Set();
    this.additions = new Map();
    this.newEndpoints = new Set();
    this.visibleLimits = new Map();
    this.graphRevealed = new Set();
    this.activeGroup = null;
    this.activeEndpoint = null;
    this.query = "";
    this.loaded = false;
    this.latestAdditions = 0;
    this.remote = false;
    this.branchLimits = new Map();
    this.branchBaselines = new Map();
    this.seenBranches = new Map();
    this.remoteResults = [];
    this.remoteResultCount = 0;
    this.resolvedSelection = null;
    this.panel.replaceChildren();
  }

  update(snapshot, trackAdditions=true) {
    this.remote = false;
    const previous = this.endpoints;
    this.origins = snapshot.origins;
    this.groups = new Map();
    this.endpoints = new Map();
    const groupKey = (origin, path) => JSON.stringify([origin, path]);

    const ensureGroup = (origin, path, visiblePath, parent = null) => {
      const key = groupKey(origin, path);
      let group = this.groups.get(key);
      if (!group) {
        group = {
          key, origin, path: visiblePath, label: parent ? visiblePath : origin, parent,
          groups: [], endpoints: [], total: 0, observations: 0,
        };
        this.groups.set(key, group);
        if (parent) parent.groups.push(group);
      }
      return group;
    };

    for (const origin of this.origins) ensureGroup(origin, "/", "/");
    for (const endpoint of snapshot.endpoints) {
      const parent = this.groups.get(groupKey(endpoint.origin, "/"));
      const pieces = endpoint.canonical.split("/").slice(1);
      const visible = endpoint.path.split("/").slice(1);
      const parents = pieces.slice(0, -1);
      let directory = parent;
      parents.forEach((_, index) => {
        const prefix = "/" + parents.slice(0, index + 1).join("/");
        if (prefix !== "/") {
          const label = endpoint.path.startsWith("/")
            ? "/" + visible.slice(0, index + 1).join("/")
            : endpoint.path;
          directory = ensureGroup(endpoint.origin, prefix, label, directory);
        }
      });
      this.endpoints.set(endpoint.id, {...endpoint, parent: directory, exactKey: groupKey(endpoint.origin, endpoint.canonical)});
    }

    let addedCount = 0;
    for (const endpoint of this.endpoints.values()) {
      const direct = this.groups.get(endpoint.exactKey);
      if (direct) {
        endpoint.parent = direct;
        if (endpoint.label && direct.parent) direct.label = endpoint.label + " · " + direct.path;
      }
      endpoint.parent.endpoints.push(endpoint);
      if (this.graphRevealed.has(sitemapGraphId(endpoint))) this.revealGraphSelection(endpoint);
      const before = previous.get(endpoint.id);
      const added = trackAdditions && this.loaded && endpoint.observations > 0 && (!before || before.observations === 0);
      if (added) {
        this.newEndpoints.add(endpoint.id);
        addedCount++;
      }
      for (let group = endpoint.parent; group; group = group.parent) {
        group.total++;
        group.observations += endpoint.observations;
        if (added) this.additions.set(group.key, (this.additions.get(group.key) || 0) + 1);
      }
    }
    this.latestAdditions = addedCount;

    for (const group of this.groups.values()) {
      group.groups.sort((a,b) => a.path.localeCompare(b.path));
      group.endpoints.sort((a,b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
    }

    if (!this.groups.has(this.activeGroup)) {
      const first = [...this.groups.values()].find(group => !group.parent && group.total);
      this.activeGroup = first?.key || null;
      if (first) this.expanded.add(first.key);
    }
    if (this.activeEndpoint && this.endpoints.has(this.activeEndpoint)) {
      this.activeGroup = this.endpoints.get(this.activeEndpoint).parent.key;
    }
    this.loaded = true;
  }

  updateRemote(snapshot) {
    const first = !this.remote;
    this.remote = true;
    this.origins = snapshot.origins;
    this.groups = new Map(snapshot.groups.map(group => [group.key, {
      ...group, groups:[], endpoints:[], parent:null,
    }]));
    this.endpoints = new Map();
    this.remoteResults = snapshot.results;
    this.remoteResultCount = snapshot.result_count;
    this.resolvedSelection = snapshot.selected;

    for (const group of this.groups.values()) {
      if (group.parent_key) {
        group.parent = this.groups.get(group.parent_key);
        group.parent.groups.push(group);
      } else if (!this.branchBaselines.has(group.key)) {
        this.branchBaselines.set(group.key, first ? group.latest : 0);
      }
    }
    if (first) {
      for (const origin of snapshot.origins) {
        const root = JSON.stringify([origin,"/"]);
        if (!this.branchBaselines.has(root)) this.branchBaselines.set(root,0);
      }
    }
    for (const row of snapshot.endpoints) {
      const parent = this.groups.get(row.parent_key);
      const item = {...row,parent};
      parent.endpoints.push(item);
      this.endpoints.set(item.id,item);
      if (this.graphRevealed.has(sitemapGraphId(item))) this.revealGraphSelection(item);
    }
    for (const key of this.branchLimits.keys()) {
      const group = this.groups.get(key);
      if (group) for (const item of [...group.groups,...group.endpoints]) {
        this.graphRevealed.add(sitemapGraphId(item));
      }
    }
    if (!this.groups.has(this.activeGroup)) {
      this.activeGroup = snapshot.groups[0]?.key ?? null;
      if (this.activeGroup) this.expanded.add(this.activeGroup);
    }
    const active = this.endpoints.get(this.activeEndpoint);
    if (active) this.activeGroup = active.parent.key;
    this.latestAdditions = 0;
    this.loaded = true;
  }

  isNew(group) {
    const root = JSON.stringify([group.origin,"/"]);
    return this.remote && group.latest > Math.max(this.branchBaselines.get(root) ?? 0, this.seenBranches.get(group.key) ?? 0);
  }

  renderRemoteSearch(panel, query, moreResults) {
    panel.replaceChildren();
    panel.hidden = !query.trim();
    if (panel.hidden) return;
    add(panel, "p", "검색 결과 " + this.remoteResultCount + "개").className = "muted";
    for (const row of this.remoteResults) this.drawEndpoint(panel, row, true);
    if (this.remoteResults.length < this.remoteResultCount) {
      add(panel, "button", "검색 결과 더 보기").onclick = moreResults;
    }
  }

  selectGroup(key) {
    if (!this.groups.has(key)) return;
    this.activeGroup = key;
    this.activeEndpoint = null;
    this.additions.delete(key);
    if (this.remote) this.seenBranches.set(key,this.groups.get(key).latest);
    this.expanded.add(key);
    this.render(this.query);
  }

  selectEndpoint(id) {
    const endpoint = this.endpoints.get(id);
    if (!endpoint) return false;
    this.activeGroup = endpoint.parent.key;
    this.activeEndpoint = id;
    for (let group = endpoint.parent; group; group = group.parent) this.expanded.add(group.key);
    this.render(this.query);
    return true;
  }

  render(query) {
    this.query = query.trim().toLowerCase();
    const scroll = this.panel.scrollTop;
    const focused = document.activeElement?.dataset?.item;
    this.panel.replaceChildren();

    if (this.query) {
      const matches = [...this.endpoints.values()].filter(item =>
        [item.origin + item.path, item.canonical, item.label, item.method + " " + item.path]
          .some(value => value?.toLowerCase().includes(this.query))
      );
      add(this.panel, "p", "전체에서 " + matches.length + "개 API").className = "muted";
      this.renderPage(this.panel, "search:" + this.query, matches, (target, item) =>
        this.drawEndpoint(target, item, true)
      );
    } else if (![...this.groups.values()].some(group => group.total)) {
      add(this.panel, "p", "아직 수집된 엔드포인트가 없습니다.").className = "muted";
    } else {
      for (const group of this.groups.values()) {
        if (!group.parent) this.drawGroup(this.panel, group);
      }
    }

    this.panel.scrollTop = scroll;
    if (focused) {
      [...this.panel.querySelectorAll("[data-item]")].find(item => item.dataset.item === focused)
        ?.focus({preventScroll:true});
    }
  }

  renderPage(parent, key, items, render) {
    const visible = this.visibleLimits.get(key) || SITEMAP_LIST_LIMIT;
    for (const item of items.slice(0, visible)) render(parent, item);
    if (visible < items.length) {
      const more = add(parent, "button", "더 보기 " + (items.length - visible) + "개");
      more.className = "sitemap-more";
      more.onclick = () => {
        this.visibleLimits.set(key, visible + SITEMAP_LIST_LIMIT);
        this.render(this.query);
      };
    }
  }

  drawGroup(parent, group) {
    const block = add(parent, "div");
    block.className = "sitemap-group";
    const row = add(block, "div");
    row.className = "sitemap-row";
    const opened = this.expanded.has(group.key);
    const toggle = add(row, "button", opened ? "−" : "+");
    toggle.className = "sitemap-toggle";
    toggle.dataset.item = "toggle:" + group.key;
    toggle.setAttribute("aria-expanded", String(opened));
    toggle.setAttribute("aria-label", group.label + (opened ? " 접기" : " 펼치기"));
    toggle.onclick = () => {
      if (opened) this.expanded.delete(group.key);
      else this.expanded.add(group.key);
      this.render(this.query);
      if (!opened && this.remote && group.remaining && !group.groups.length && !group.endpoints.length) {
        this.onMore(group.key);
      }
    };
    const button = add(row, "button");
    button.dataset.item = "group:" + group.key;
    button.dataset.path = group.path;
    button.dataset.count = String(group.total);
    button.setAttribute("aria-current", String(this.activeGroup === group.key && !this.activeEndpoint));
    add(button, "span", group.label);
    add(button, "small", group.total + " API");
    const count = this.additions.get(group.key);
    if (this.isNew(group) || (!this.remote && count)) {
      add(button, "small", this.remote ? "새 경로" : "+" + count).className = "sitemap-new";
    }
    button.onclick = () => this.onGroup(group.key);
    if (opened) {
      const child = add(block, "div");
      child.className = "sitemap-children";
      this.renderPage(child, group.key + ":groups", group.groups, (target, item) => this.drawGroup(target, item));
      this.renderPage(child, group.key + ":endpoints", group.endpoints, (target, item) => this.drawEndpoint(target, item));
      if (this.remote && group.remaining) {
        add(child, "button", "가지 더 보기").onclick = () => this.onMore(group.key);
      }
    }
  }

  drawEndpoint(parent, endpoint, showOrigin = false) {
    const button = add(parent, "button");
    button.className = "sitemap-leaf";
    button.dataset.item = "endpoint:" + endpoint.id;
    button.setAttribute("aria-current", String(this.activeEndpoint === endpoint.id));
    const title = (endpoint.label ? endpoint.label + " · " : "") + endpoint.method + " " + endpoint.path;
    add(button, "span", title);
    const state = endpoint.reference_key ? "JS 참조 · HTTP 미관찰" : endpoint.observations ? "" : "현재 원본 없음";
    const metadata = [showOrigin ? endpoint.origin : "", state]
      .filter(Boolean).join(" · ");
    if (metadata) add(button, "small", metadata);
    button.title = endpoint.origin + endpoint.path;
    button.onclick = () => this.onEndpoint(endpoint.id);
  }

  revealGraphSelection(item) {
    for (; item; item = item.parent) this.graphRevealed.add(sitemapGraphId(item));
  }

  graphData(observedOnly = false) {
    const eligible = item => !observedOnly || item.observations > 0;
    const groups = [...this.groups.values()].filter(group => group.total && eligible(group));
    const children = new Map([[null,groups.filter(group => !group.parent)]]);
    for (const group of groups) {
      children.set(group.key, [...group.groups,...group.endpoints].filter(eligible));
    }

    const visible = new Set(this.graphRevealed);
    const pending = [null];
    let remaining = SITEMAP_INITIAL_NODES;
    for (const key of pending) {
      for (const item of children.get(key).slice(0,SITEMAP_DRAW_LIMIT)) {
        visible.add(sitemapGraphId(item));
        if (item.key) pending.push(item.key);
        if (!--remaining) break;
      }
      if (!remaining) break;
    }

    const nodes = [], edges = [];
    let shown = 0;
    function append(node, parent) {
      nodes.push(node);
      if (parent) edges.push({
        id:JSON.stringify([parent.id,node.id]), source:parent.id, target:node.id,
        kind:"SITEMAP_CONTAINS", verification_state:"OBSERVED", structural:true,
      });
    }
    const draw = (key, parent, level) => {
      const hidden = [];
      for (const item of children.get(key)) {
        const id = sitemapGraphId(item);
        if (!visible.has(id)) {
          hidden.push(id);
          continue;
        }
        shown++;
        if (item.key) {
          const node = {
            id, kind:item.parent ? "PATH_GROUP" : "ORIGIN", label:item.label, level,
            caption:this.isNew(item) ? item.label + "\n새 경로" : item.label,
            facts:{group_key:item.key},
          };
          append(node, parent);
          draw(item.key, node, level + 1);
        } else append(sitemapEndpointNode(item, level), parent);
      }
      if (hidden.length) append({
        id:"SITEMAP_MORE:" + key, kind:"SITEMAP_MORE", label:"더 보기 " + hidden.length + "개",
        level, facts:{reveal:hidden.slice(0,SITEMAP_DRAW_LIMIT)},
      }, parent);
      else if (this.remote && key && this.groups.get(key).remaining) append({
        id:"SITEMAP_MORE:" + key, kind:"SITEMAP_MORE", label:"가지 더 보기",
        level, facts:{branch:key},
      }, parent);
    };
    draw(null, null, 0);
    const total = [...children.values()].reduce((sum,items) => sum + items.length,0);
    return {nodes,edges,total,shown};
  }
}

function sitemapGraphPositions({nodes,edges}, previous) {
  const children = new Map(nodes.map(node => [node.id,[]]));
  const parents = new Set();
  for (const {source,target} of edges) {
    children.get(source).push(target);
    parents.add(target);
  }
  const rows = new Map();
  const spacing = 64;
  let row = 0;
  function place(id) {
    const branches = children.get(id).map(place);
    const y = branches.length ? (branches[0] + branches.at(-1)) / 2 : row++ * spacing;
    rows.set(id,y);
    return y;
  }
  for (const {id} of nodes) if (!parents.has(id)) place(id);

  const positions = new Map();
  const columns = new Map();
  for (const {id,level} of nodes) {
    const x = level * 240;
    if (!columns.has(x)) columns.set(x,[]);
    const saved = previous?.get(id);
    if (saved?.x === x) {
      positions.set(id,saved);
      columns.get(x).push(saved.y);
    }
  }
  for (const {id,level} of nodes) {
    if (positions.has(id)) continue;
    const x = level * 240;
    const occupied = columns.get(x);
    let y = rows.get(id);
    while (occupied.some(other => Math.abs(y - other) < spacing)) y += spacing;
    positions.set(id,{x,y});
    occupied.push(y);
  }
  return positions;
}
