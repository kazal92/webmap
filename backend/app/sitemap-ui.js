"use strict";

const SITEMAP_DRAW_LIMIT = 16;
const SITEMAP_LIST_LIMIT = 50;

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
    this.panel.replaceChildren();
  }

  update(snapshot, trackAdditions=true) {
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

  selectGroup(key) {
    if (!this.groups.has(key)) return;
    this.activeGroup = key;
    this.activeEndpoint = null;
    this.additions.delete(key);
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
    } else if (!this.endpoints.size) {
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
    if (count) add(button, "small", "+" + count).className = "sitemap-new";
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
    add(button, "small", (showOrigin ? endpoint.origin + " · " : "") +
      (endpoint.observations ? "관찰 " + endpoint.observations + "건" : "현재 원본 없음"));
    button.title = endpoint.origin + endpoint.path;
    button.onclick = () => this.onEndpoint(endpoint.id);
  }

  graphData(observedOnly = false) {
    const group = this.groups.get(this.activeGroup);
    if (!group) return {nodes:[],edges:[],total:0,shown:0};

    function groupNode(item, level) {
      return {
        id:"PATH_GROUP:" + item.key, kind:item.parent ? "PATH_GROUP" : "ORIGIN", label:item.label,
        caption:item.label + "\n" + item.total + " API", level, facts:{group_key:item.key},
      };
    }

    const root = groupNode(group, 0);
    const options = [
      ...group.groups.filter(item => !observedOnly || item.observations).map(item => groupNode(item, 1)),
      ...group.endpoints.filter(item => !observedOnly || item.observations).map(item => {
        const label = (item.label ? item.label + " · " : "") + item.method + " " + item.path;
        return {
          id:"ENDPOINT:" + item.id, kind:"ENDPOINT", label, level:1,
          caption:label + "\n" + (item.observations ? "관찰 " + item.observations + "건" : "현재 원본 없음"),
          facts:{endpoint_id:item.id, origin:item.origin},
        };
      }),
    ];
    const visible = options.slice(0, SITEMAP_DRAW_LIMIT);
    const selected = options.find(node => node.facts.endpoint_id === this.activeEndpoint);
    if (selected && !visible.includes(selected)) visible.push(selected);
    return {
      nodes:[root,...visible], total:options.length, shown:visible.length,
      edges:visible.map(item => ({
        id:JSON.stringify([root.id,item.id]), source:root.id, target:item.id, kind:"SITEMAP_CONTAINS",
        verification_state:"OBSERVED", structural:true,
      })),
    };
  }
}
