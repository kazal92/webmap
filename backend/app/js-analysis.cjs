"use strict";
// AST만 읽는다. 캡처된 JavaScript를 로드하거나 실행하지 않는다.
const { parse } = require("@babel/parser");
const traverse = require("@babel/traverse").default;
const { TraceMap, originalPositionFor } = require("@jridgewell/trace-mapping");
const fs = require("node:fs");

const input = JSON.parse(fs.readFileSync(0, "utf8"));
let map = null;
if (input.map) {
  try { map = new TraceMap(input.map); }
  catch { map = null; }
}
function mappedLocation(line, column) {
  if (!map) return null;
  try {
    const point = originalPositionFor(map,{line,column});
    if (point.source && point.source.length <= 2048 && point.line != null && point.column != null) {
      return {file:point.source,line:point.line,column:point.column + 1};
    }
  } catch {}
  return null;
}
if (input.position) {
  const {line,column} = input.position;
  process.stdout.write(JSON.stringify({original:mappedLocation(line,column - 1)}));
  process.exit(0);
}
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

const calls=[], edges=[], hints=[], strings=[], seenFunctions=new Map();
let stringsLimited=false;
const methods=new Set(["GET","POST","PUT","PATCH","DELETE","HEAD","OPTIONS"]);
const lineMap = new Map();
function location(node) {
  const {line,column}=node.loc.start;
  const result={line,column:column+1};
  if (map) {
    const key=line+":"+column;
    if (!lineMap.has(key)) lineMap.set(key,mappedLocation(line,column));
    const original = lineMap.get(key);
    if (original) result.original = original;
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
function objectKeys(node) {
  if (node?.type !== "ObjectExpression") return [];
  return node.properties.flatMap(entry => entry.type === "ObjectProperty" && !entry.computed &&
    ["Identifier", "StringLiteral"].includes(entry.key.type) ? [entry.key.name ?? entry.key.value] : []).slice(0, 100);
}
function add(path, library, method, address, base=null, fields=[]) {
  if (calls.length >= 5000) return;
  calls.push({library,method:methods.has(method) ? method : null,
    target:address.value,dynamic:address.dynamic,base,function:functionRef(path.getFunctionParent()),...location(path.node),
    ...(input.strings ? {range:[path.node.start,path.node.end]} : {}),
    ...(input.strings && fields.length ? {fields} : {})});
}
function selectMethod(config, key, fallback) {
  if (!config) return fallback;
  if (config.type !== "ObjectExpression" || config.properties.some(p=>p.type === "SpreadElement" || p.computed)) return null;
  const value=property(config,key);
  return value ? literal(value).value?.toUpperCase() : fallback;
}
function addString(path, value, dynamic=false) {
  if (!input.strings || value == null) return;
  if (value.length>2048 || strings.length>=8000) {
    stringsLimited=true;
    return;
  }
  const {start,end} = path.node;
  const range = end - start > 2 ? [start + 1,end - 1] : [start,end];
  strings.push({value,dynamic,range,function:functionRef(path.getFunctionParent()),...location(path.node)});
}
traverse(ast,{
  StringLiteral(path) { addString(path,path.node.value); },
  DirectiveLiteral(path) { addString(path,path.node.value); },
  TemplateLiteral(path) {
    if (!input.strings) return;
    const address=literal(path.node);
    if (address.value==null) stringsLimited=true;
    addString(path,address.value,address.dynamic);
  },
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
      const body=input.strings ? property(b,"body") : null;
      const fields=body?.type === "CallExpression" && dotted(body.callee) === "JSON.stringify" &&
        !path.scope.getBinding("JSON") ? objectKeys(body.arguments[0]) : [];
      return add(path,"fetch",selectMethod(b,"method","GET"),boundLiteral(path,a),null,fields);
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
        edges.push({from:functionRef(from),to:functionRef(definition),...location(n),
          ...(input.strings ? {range:[n.start,n.end]} : {})});
      }
    }
  }
});
const comments = (ast.comments || []).flatMap(c => {
  const match=c.value.match(/(?:^|\s)(\/api\/[A-Za-z0-9_./-]+)/);
  return match ? [{library:"comment",method:null,target:match[1],dynamic:false,base:null,function:null,...location(c)}] : [];
}).slice(0,200);
const output = {status:"OK", functions:[...seenFunctions.values()], edges, hints, calls:[...calls,...comments],
  ...(input.strings ? {strings,stringsLimited,callsLimited:calls.length>=5000} : {})};
// 유효한 문자 쌍은 유지하고 JS 문자열의 짝 없는 UTF-16 코드 단위는 문자 그대로 표시한다.
const stringEncoding = (_key, value) => typeof value === "string" ? value.replace(/[\uD800-\uDFFF]/gu,
  char => "\\u" + char.charCodeAt(0).toString(16).padStart(4, "0")) : value;
process.stdout.write(JSON.stringify(output, input.strings ? stringEncoding : null));
