"use strict";

const SITEMAP_LIST_LIMIT = 50;
const sitemapOrder = new Intl.Collator(undefined, {numeric:true, sensitivity:"base"});

function compareSitemapItems(a, b) {
  return sitemapOrder.compare(a.path,b.path) || a.path.localeCompare(b.path) ||
    (a.method ?? "").localeCompare(b.method ?? "") ||
    (a.key ?? a.canonical).localeCompare(b.key ?? b.canonical);
}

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
  constructor(panel, selectGroup, selectEndpoint) {
    this.panel = panel;
    this.onGroup = selectGroup;
    this.onEndpoint = selectEndpoint;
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
    this.activeGroup = null;
    this.activeEndpoint = null;
    this.query = "";
    this.loaded = false;
    this.latestAdditions = 0;
    this.remote = false;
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
      group.groups.sort(compareSitemapItems);
      group.endpoints.sort(compareSitemapItems);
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
    }
    for (const group of this.groups.values()) {
      group.groups.sort(compareSitemapItems);
      group.endpoints.sort(compareSitemapItems);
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

  graphData(observedOnly = false) {
    const eligible = item => !observedOnly || item.observations > 0;
    const roots = [...this.groups.values()].filter(group => !group.parent && group.total && eligible(group));
    const nodes = [], edges = [];
    function append(node, parent) {
      nodes.push(node);
      if (parent) edges.push({
        id:JSON.stringify([parent.id,node.id]), source:parent.id, target:node.id,
        kind:"SITEMAP_CONTAINS", verification_state:"OBSERVED", structural:true,
      });
    }
    const draw = (item, parent, level) => {
      if (!item.key) {
        append(sitemapEndpointNode(item, level), parent);
        return;
      }
      const node = {
        id:sitemapGraphId(item), kind:item.parent ? "PATH_GROUP" : "ORIGIN", label:item.label, level,
        caption:this.isNew(item) ? item.label + "\n새 경로" : item.label,
        facts:{group_key:item.key},
      };
      append(node, parent);
      for (const child of [...item.groups,...item.endpoints].filter(eligible).sort(compareSitemapItems)) {
        draw(child, node, level + 1);
      }
    };
    for (const root of roots.sort(compareSitemapItems)) draw(root, null, 0);
    return {nodes,edges,total:nodes.length};
  }
}

function sitemapGraphPositions({nodes,edges}, direction = "horizontal") {
  const vertical = direction === "vertical";
  const children = new Map(nodes.map(node => [node.id,[]]));
  const parents = new Set();
  for (const {source,target} of edges) {
    children.get(source).push(target);
    parents.add(target);
  }
  const siblings = new Map();
  const spacing = vertical ? 224 : 64;
  let leaf = 0;
  function place(id) {
    const branches = children.get(id).map(place);
    const offset = branches.length ? (branches[0] + branches.at(-1)) / 2 : leaf++ * spacing;
    siblings.set(id,offset);
    return offset;
  }
  for (const {id} of nodes) if (!parents.has(id)) place(id);

  return new Map(nodes.map(({id,level}) => [id,vertical ? {x:siblings.get(id),y:level * 96} : {x:level * 240,y:siblings.get(id)}]));
}
