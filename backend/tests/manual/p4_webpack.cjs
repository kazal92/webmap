// 격리된 테스트 입력만 빌드한다.
const fs = require("node:fs");
const path = require("node:path");
const {createRequire} = require("node:module");
const webpack = createRequire(path.resolve("backend/package.json"))("webpack");
const root = process.argv[2];

fs.writeFileSync(path.join(root,"entry.js"), 'export function open(){return import(/* webpackChunkName: "detail-chunk" */ "./detail.js").then(x=>x.detail())} globalThis.openProduct = open;');
fs.writeFileSync(path.join(root,"detail.js"), 'export function detail() {\n  return fetch("/api/items/detail?id=P4_PRIVATE_FIXTURE", {method:"POST"});\n}');
webpack({
  mode:"production", context:root, entry:"./entry.js", devtool:"source-map",
  optimization:{minimize:false}, output:{path:path.join(root,"dist"),filename:"entry.js",chunkFilename:"[name].js"}
},(error,stats)=>{
  if(error || stats.hasErrors()){
    console.error(error || stats.toString("errors-only"));
    process.exitCode=1;
  }
});
