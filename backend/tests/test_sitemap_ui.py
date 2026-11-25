import shutil
import subprocess
from pathlib import Path

import pytest


def test_sitemap_graph_keeps_hierarchy_and_bounds_the_initial_view():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js 필요")
    script = Path(__file__).resolve().parents[1] / "app" / "sitemap-ui.js"
    checks = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {SitemapView, sitemapGraphPositions} = vm.runInNewContext(
  fs.readFileSync(process.argv[1], 'utf8') + '\n({SitemapView, sitemapGraphPositions});'
);
const origin = 'https://fixture.invalid';
const endpoint = (id, path, observations=1) => ({
  id, origin, path, canonical:path, method:'GET', observations,
});
const tree = new SitemapView({replaceChildren(){}}, ()=>{}, ()=>{});
tree.render = ()=>{};
tree.update({origins:[origin],endpoints:[
  endpoint(1,'/category/dashboard'), endpoint(2,'/_next/image'), endpoint(3,'/login'),
  endpoint(4,'/category/reports/monthly'), endpoint(5,'/archive/stale',0),
]});
const initial = tree.graphData();
const group = [...tree.groups.values()].find(item => item.path === '/category');
tree.selectGroup(group.key);
assert.equal(JSON.stringify(tree.graphData()), JSON.stringify(initial));
tree.selectEndpoint(4);
assert.equal(JSON.stringify(tree.graphData()), JSON.stringify(initial));
const byLabel = label => initial.nodes.find(item => item.label === label);
const linked = (from,to) => initial.edges.some(edge =>
  edge.source === byLabel(from).id && edge.target === byLabel(to).id);
assert(linked(origin,'/category'));
assert(linked('/category','/category/reports'));
assert(linked('/category/reports','GET /category/reports/monthly'));
assert(linked('/_next','GET /_next/image'));
assert(!tree.graphData(true).nodes.some(item => item.label.includes('/archive')));
assert(!initial.nodes.some(item => (item.caption || item.label).includes('관찰')));
const positions = sitemapGraphPositions(initial);
assert.equal(positions.size,initial.nodes.length);
assert(initial.edges.every(edge => positions.get(edge.source).x < positions.get(edge.target).x));

const many = Array.from({length:1001}, (_,i) =>
  endpoint(i+10, '/api/group-'+String(Math.floor(i/20)).padStart(3,'0')+'/child-'+i));
tree.update({origins:[origin],endpoints:[...many,endpoint(3,'/login')]});
const preview = tree.graphData();
assert(preview.shown <= 120);
assert(preview.total > 1000);
const more = preview.nodes.find(item => item.kind === 'SITEMAP_MORE');
assert(more.facts.reveal.length > 0);
for (const id of more.facts.reveal) tree.graphRevealed.add(id);
let expanded = tree.graphData();
assert(expanded.shown > preview.shown);
assert(preview.nodes.filter(item => item.kind !== 'SITEMAP_MORE').every(item =>
  expanded.nodes.some(added => item.id === added.id)));
const hidden = many.at(-1);
assert(!expanded.nodes.some(item => item.id === 'ENDPOINT:'+hidden.id));
tree.revealGraphSelection(tree.endpoints.get(hidden.id));
expanded = tree.graphData();
assert(expanded.edges.some(edge => edge.target === 'ENDPOINT:'+hidden.id));
const fitted = sitemapGraphPositions(preview);
const extended = sitemapGraphPositions(expanded,fitted);
assert([...fitted].every(([id,position]) => !extended.has(id) || extended.get(id) === position));
"""
    subprocess.run([node, "-e", checks, str(script)], check=True, timeout=10)
