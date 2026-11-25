"use strict";
// AST만 읽는다. 캡처된 JavaScript를 로드하거나 실행하지 않는다.
const { parse } = require("@babel/parser");
const traverse = require("@babel/traverse").default;
const { TraceMap, originalPositionFor } = require("@jridgewell/trace-mapping");
const fs = require("node:fs");

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const ast = (() => {
  try {
    return parse(input.text, {sourceType:"unambiguous",plugins:["jsx","typescript"]});
  } catch {
    return null;
  }
})();
if (!ast) {
  process.stdout.write(JSON.stringify({status:"PARSE_ERROR"}));
  process.exit(0);
}

function dotted(n) {
  if (n?.type === "Identifier") return n.name;
  if (n?.type === "MemberExpression" && !n.computed) return dotted(n.object)+"."+dotted(n.property);
  return "";
}
function property(object, name) {
  return object?.type === "ObjectExpression" ? object.properties.find(p =>
    p.type === "ObjectProperty" && !p.computed && (p.key.name || p.key.value) === name)?.value : null;
}
function literal(n) {
  if (n?.type === "StringLiteral" && n.value.length <= 2048) return {value:n.value,dynamic:false};
  if (n?.type === "TemplateLiteral") {
    const value=n.quasis.map(q=>q.value.cooked ?? q.value.raw).join("{dynamic}");
    return {value:value.length<=2048?value:null,dynamic:n.expressions.length>0 || value.length>2048};
  }
  return {value:null,dynamic:true};
}
function boundLiteral(path, node) {
  if (node?.type === "Identifier") {
    const binding = path.scope.getBinding(node.name);
    if (binding?.constant && binding.path.isVariableDeclarator()) return literal(binding.path.node.init);
  }
  return literal(node);
}
function axiosBinding(path,n) {
  if (n?.type !== "Identifier") return false;
  const binding=path.scope.getBinding(n.name);
  return n.name==="axios" && !binding ||
    Boolean(binding?.path.isImportDefaultSpecifier() && binding.path.parent.source.value==="axios");
}
function clientBase(path, identifier) {
  const binding = path.scope.getBinding(identifier?.name || "");
  const init = binding?.constant && binding.path.isVariableDeclarator() ? binding.path.node.init : null;
  if (init?.type !== "CallExpression" || init.callee.type !== "MemberExpression"
      || dotted(init.callee.property) !== "create" || !axiosBinding(path,init.callee.object)) return undefined;
  return staticBase(init.arguments[0]);
}

function staticBase(config) {
  if (!config) return null;
  if (config.type!=="ObjectExpression" || config.properties.some(p=>p.type==="SpreadElement" || p.computed)) return "{dynamic}";
  const prop=property(config,"baseURL");
  return prop ? literal(prop).value || "{dynamic}" : null;
}

const calls=[], edges=[], hints=[], seenFunctions=new Map();
const methods=new Set(["GET","POST","PUT","PATCH","DELETE","HEAD","OPTIONS"]);
const lineMap = new Map();
let map = null;
if (input.map) {
  try { map = new TraceMap(input.map); }
  catch { map = null; }
}
function location(node) {
  const {line,column}=node.loc.start;
  const result={line,column:column+1};
  if (map) {
    const key=line+":"+column;
    if (!lineMap.has(key)) {
      try { lineMap.set(key,originalPositionFor(map,{line,column})); }
      catch { lineMap.set(key,null); }
    }
    const p=lineMap.get(key);
    if (p?.source && p.source.length<=2048 && p.line != null && p.column != null) result.original={file:p.source,line:p.line,column:p.column+1};
  }
  return result;
}
function name(fn) {
  const n=fn.node;
  return n.id?.name || (fn.parentPath.isVariableDeclarator() ? fn.parentPath.node.id.name : null)
    || n.key?.name || "(anonymous)";
}
function functionRef(fn) {
  if (!fn) return null;
  const key=String(fn.node.start);
  if (!seenFunctions.has(key)) seenFunctions.set(key,{id:key,name:name(fn),...location(fn.node)});
  return key;
}
function add(path, library, method, address, base=null) {
  if (calls.length >= 5000) return;
  calls.push({library,method:methods.has(method) ? method : null,
    target:address.value,dynamic:address.dynamic,base,function:functionRef(path.getFunctionParent()),...location(path.node)});
}
function selectMethod(config, key, fallback) {
  if (!config) return fallback;
  if (config.type !== "ObjectExpression" || config.properties.some(p=>p.type === "SpreadElement" || p.computed)) return null;
  const value=property(config,key);
  return value ? literal(value).value?.toUpperCase() : fallback;
}
traverse(ast,{
  ImportDeclaration(path) {
    if (hints.length<500) hints.push({kind:"IMPORT",...location(path.node)});
  },
  JSXAttribute(path) {
    const node=path.node;
    const value=node.value;
    if (path.parent.name?.name==="a" && node.name.name==="href") {
      add(path,"navigation",null,boundLiteral(path,value?.expression||value));
    }
    if (hints.length<500 && /^on[A-Z][A-Za-z]+$/.test(node.name.name || "") && value?.type==="JSXExpressionContainer") {
      const binding = path.scope.getBinding(value.expression.name || "");
      const def=binding?.path.isFunctionDeclaration()?binding.path:binding?.path.isVariableDeclarator()?binding.path.get("init"):null;
      if (def?.isFunction()) hints.push({kind:"JSX_HANDLER",function:functionRef(def),...location(node)});
    }
  },
  CallExpression(path) {
    const n=path.node, c=n.callee, d=dotted(c), [a,b]=n.arguments;
    if (["location.assign","location.replace","window.location.assign","window.location.replace"].includes(d)) {
      return add(path,"navigation",null,boundLiteral(path,a));
    }
    if (c.type==="Import" && hints.length<500) hints.push({kind:"DYNAMIC_IMPORT",...location(n)});
    if (d==="fetch" && !path.scope.getBinding("fetch") || d==="window.fetch" || d==="globalThis.fetch") {
      return add(path,"fetch",selectMethod(b,"method","GET"),boundLiteral(path,a));
    }
    if (axiosBinding(path,c)) {
      const config = a?.type==="ObjectExpression" ? a : b;
      return add(path,"axios",selectMethod(config,"method","GET"),
        boundLiteral(path,a?.type==="ObjectExpression" ? property(a,"url") : a),
        staticBase(config));
    }
    if (c.type==="MemberExpression" && !c.computed) {
      const method=dotted(c.property).toUpperCase();
      const base=clientBase(path,c.object);
      if (methods.has(method) && (axiosBinding(path,c.object) || base !== undefined)) {
        return add(path,"axios",method,boundLiteral(path,a),base);
      }
      const binding=c.object.type==="Identifier" && path.scope.getBinding(c.object.name);
      const init=binding?.constant && binding.path.isVariableDeclarator() && binding.path.node.init;
      if (d.endsWith(".open") && init?.type==="NewExpression" && dotted(init.callee)==="XMLHttpRequest") {
        return add(path,"XMLHttpRequest",literal(a).value?.toUpperCase(),boundLiteral(path,b));
      }
    }
    if (d==="$.ajax" || d==="jQuery.ajax") {
      const config = a?.type==="ObjectExpression" ? a : b;
      return add(path,"jQuery.ajax",selectMethod(config,property(config,"method")?"method":"type","GET"),
        boundLiteral(path,a?.type==="ObjectExpression" ? property(a,"url") : a));
    }
    if (c.type === "Identifier" && edges.length < 5000) {
      const binding = path.scope.getBinding(c.name);
      if (!binding?.constant) return;
      const definition = binding.path.isFunctionDeclaration() ? binding.path :
        binding.path.isVariableDeclarator() ? binding.path.get("init") : null;
      const from = path.getFunctionParent();
      if (from && definition?.isFunction()) {
        edges.push({from:functionRef(from),to:functionRef(definition),...location(n)});
      }
    }
  }
});
const comments = (ast.comments || []).flatMap(c => {
  const match=c.value.match(/(?:^|\s)(\/api\/[A-Za-z0-9_./-]+)/);
  return match ? [{library:"comment",method:null,target:match[1],dynamic:false,base:null,function:null,...location(c)}] : [];
}).slice(0,200);
process.stdout.write(JSON.stringify({status:"OK", functions:[...seenFunctions.values()], edges, hints, calls:[...calls,...comments]}));
