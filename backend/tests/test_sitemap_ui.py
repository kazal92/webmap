import shutil
import subprocess
from pathlib import Path

import pytest


def test_sitemap_graph_shows_every_path_in_natural_order():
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
const vertical = sitemapGraphPositions(initial,'vertical');
assert(initial.edges.every(edge => vertical.get(edge.source).y < vertical.get(edge.target).y));
assert.equal(vertical.get(byLabel('/category').id).y,vertical.get(byLabel('/_next').id).y);
assert.equal(positions.get(byLabel('/category').id).x,positions.get(byLabel('/_next').id).x);
const bottomNodes = initial.nodes.filter(node => node.kind === 'ENDPOINT');
for (const [i,node] of bottomNodes.entries()) {
  for (const other of bottomNodes.slice(i+1)) {
    assert(Math.abs(vertical.get(node.id).x-vertical.get(other.id).x)>192);
  }
}

const many = Array.from({length:1001}, (_,i) =>
  endpoint(i+10, '/api/group-'+String(Math.floor(i/20)).padStart(3,'0')+'/child-'+i));
tree.update({origins:[origin],endpoints:[...many,endpoint(3,'/login')]});
const full = tree.graphData();
assert.equal(full.nodes.filter(item => item.kind === 'ENDPOINT').length,1002);
assert(full.edges.some(edge => edge.target === 'ENDPOINT:'+many.at(-1).id));
assert(!full.nodes.some(item => item.kind === 'SITEMAP_MORE'));
const orders = [endpoint(3,'/orders/10'),endpoint(1,'/orders/2'),
  {...endpoint(2,'/orders/2'),method:'POST'},endpoint(4,'/users/1')];
tree.update({origins:[origin],endpoints:orders});
const before = sitemapGraphPositions(tree.graphData());
tree.update({origins:[origin],endpoints:[...orders,endpoint(5,'/orders/3')]});
const after = sitemapGraphPositions(tree.graphData());
assert.deepEqual([1,2,5,3,4].sort((a,b)=>after.get('ENDPOINT:'+a).y - after.get('ENDPOINT:'+b).y),[1,2,5,3,4]);
assert(after.get('ENDPOINT:3').y > before.get('ENDPOINT:3').y);
"""
    subprocess.run([node, "-e", checks, str(script)], check=True, timeout=10)
