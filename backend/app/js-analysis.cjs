"use strict";
// AST만 읽는다. 캡처된 JavaScript를 로드하거나 실행하지 않는다.
const { parse } = require("@babel/parser");
const traverse = require("@babel/traverse").default;
const { TraceMap, originalPositionFor } = require("@jridgewell/trace-mapping");
const fs = require("node:fs");

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const scanBundle = (input.strings || input.bundleOnly) && input.text.includes("TURBOPACK");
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

function stableValue(path) {
  if (!path?.isIdentifier()) return path;
  const binding = path.scope.getBinding(path.node.name);
  return binding?.constant && binding.path.isVariableDeclarator() ? binding.path.get("init") : path;
}

function objectValue(path, key) {
  if (!path?.isObjectExpression()) return null;
  const props = path.get("properties");
  if (props.some(prop => !prop.isObjectProperty() || prop.node.computed)) return null;
  return props.findLast(prop => (prop.node.key.name ?? prop.node.key.value) === key)?.get("value");
}

function member(path, key) {
  return path?.isMemberExpression({computed:false}) && path.node.property.name === key;
}

function turbopackFactory(path) {
  for (let fn = path.getFunctionParent(); fn; fn = fn.getFunctionParent()) {
    const array = fn.parentPath;
    if (!array.isArrayExpression() || !array.parentPath.isCallExpression()) continue;
    const push = array.parentPath.get("callee");
    if (!member(push, "push")) continue;
    const receiver = push.get("object");
    const namespace = receiver.isLogicalExpression({operator:"||"}) ? receiver.get("left") : receiver;
    if (member(namespace, "TURBOPACK") && namespace.get("object").isIdentifier({name:"globalThis"})
        && !namespace.scope.getBinding("globalThis") && fn.get("params")[0]?.isIdentifier()) return fn;
  }
  return null;
}

function runtimeMethod(path, key, factory) {
  if (!factory || !member(path, key)) return false;
  const runtime = factory.get("params")[0];
  const object = path.get("object");
  return object.isIdentifier({name:runtime.node.name})
    && object.scope.getBinding(object.node.name)?.path.node === runtime.node;
}

function factoryIds(factory) {
  const ids = [];
  const items = factory.parentPath.get("elements");
  for (let i = factory.key - 1; i > 0 && items[i].isNumericLiteral(); i--) {
    if (Number.isSafeInteger(items[i].node.value)) ids.push(items[i].node.value);
  }
  return ids;
}

function localFunction(path) {
  if (!path?.isIdentifier()) return null;
  const binding = path.scope.getBinding(path.node.name);
  if (!binding?.constant) return null;
  const definition = binding.path.isFunctionDeclaration() ? binding.path : stableValue(path);
  return definition?.isFunction() ? definition : null;
}

function propertyWasWritten(path, names, unknown = true) {
  const binding = path?.isIdentifier() && path.scope.getBinding(path.node.name);
  return Boolean(binding?.referencePaths?.some(ref => {
    const parent = ref.parentPath;
    const assignment = parent.parentPath;
    if (!parent.isMemberExpression() || parent.get("object").node !== ref.node) return false;
    const key = parent.node.computed ? parent.node.property.value : parent.node.property.name;
    if (key == null ? !unknown : !names.has(key)) return false;
    return (assignment.isAssignmentExpression() && assignment.get("left").node === parent.node)
      || assignment.isUpdateExpression() || assignment.isUnaryExpression({operator:"delete"});
  }));
}

function axiosFactory(path) {
  if (!path?.isCallExpression() || !member(path.get("callee"), "create")) return false;
  const client = path.get("callee.object");
  if (axiosBinding(path, client.node)) return true;
  // Bundled Axios exposes these members on the same factory binding.
  return client.isIdentifier() && client.scope.getBinding(client.node.name)?.constant
    && propertyWasWritten(client, new Set(["AxiosHeaders"]), false)
    && propertyWasWritten(client, new Set(["isAxiosError"]), false);
}

function symbol(path, fn, aliases) {
  if (!path?.node) return null;
  if (path.isIdentifier()) {
    const binding = path.scope.getBinding(path.node.name);
    if (fn && binding?.constant && binding.kind === "param") {
      const index = fn.node.params.findIndex(param => param === binding.path.node);
      if (index >= 0) return {index};
    }
  }
  const value = stableValue(path);
  if (value?.node && aliases.size < 24 && !aliases.has(value.node) && value.node !== path.node) {
    aliases.add(value.node);
    return symbol(value, fn, aliases);
  }
  const address = literal(path.node);
  return address.dynamic || address.value == null ? null : {value:address.value, position:point(path)};
}

function point(path) {
  return {...location(path.node), range:[path.node.start,path.node.end]};
}

function callsIn(fn, visit) {
  fn.traverse({
    Function(path) { path.skip(); },
    CallExpression(path) { visit(path); }
  });
}

const requestHelpers = new Map();
const addressOptions = new Set(["url","method","baseURL","allowAbsoluteUrls"]);
const baseOptions = new Set(["baseURL","allowAbsoluteUrls"]);

function clientBaseWasWritten(path) {
  if (propertyWasWritten(path, new Set(["defaults"]))) return true;
  const binding = path?.isIdentifier() && path.scope.getBinding(path.node.name);
  return Boolean(binding?.referencePaths?.some(ref => {
    const defaults = ref.parentPath;
    const property = defaults.parentPath;
    if (!member(defaults,"defaults") || !property.isMemberExpression()
        || property.get("object").node !== defaults.node) return false;
    const key = property.node.computed ? property.node.property.value : property.node.property.name;
    const parent = property.parentPath;
    return (key == null || baseOptions.has(key)) && (
      parent.isAssignmentExpression() && parent.get("left").node === property.node
      || parent.isUpdateExpression() || parent.isUnaryExpression({operator:"delete"}));
  }));
}

function requestHelper(fn) {
  if (requestHelpers.has(fn.node)) return requestHelpers.get(fn.node);
  const found = [];
  callsIn(fn, path => {
    const [arg] = path.get("arguments");
    const client = symbol(path.get("callee"), fn, new Set());
    const config = stableValue(arg);
    if (client?.index == null || !config?.isObjectExpression()
        || config.get("properties").some(prop => !prop.isObjectProperty() || prop.node.computed)
        || propertyWasWritten(arg, addressOptions)
        || objectValue(config,"baseURL") || objectValue(config,"allowAbsoluteUrls")) return;
    const method = symbol(objectValue(config,"method"), fn, new Set());
    const target = symbol(objectValue(config,"url"), fn, new Set());
    if (method && target) found.push({client:client.index, method, target, request:point(path)});
  });
  const result = found.length === 1 ? found[0] : null;
  requestHelpers.set(fn.node, result);
  return result;
}

function bindSymbol(value, args, fn) {
  return value.index == null ? value : symbol(args[value.index], fn, new Set());
}

function wrapper(fn) {
  const result = [];
  callsIn(fn, path => {
    const args = path.get("arguments");
    const callee = path.get("callee");
    if (args.some(arg => arg.isSpreadElement())) return;
    let client = callee;
    let creation = stableValue(client);
    let request = null;
    if (!axiosFactory(creation)) {
      const helper = localFunction(callee);
      if (!helper || helper === fn || !args.some(arg => axiosFactory(stableValue(arg)))) return;
      request = requestHelper(helper);
      if (!request) return;
      client = args[request.client];
      creation = stableValue(client);
      if (!axiosFactory(creation)) return;
    }
    if (clientBaseWasWritten(client)) return;
    const config = creation.get("arguments")[0];
    if (objectValue(config,"allowAbsoluteUrls")) return;
    const base = symbol(objectValue(config,"baseURL"), fn, new Set());
    let method, target;
    if (request) {
      method = bindSymbol(request.method, args, fn);
      target = bindSymbol(request.target, args, fn);
    } else {
      const config = stableValue(args[0]);
      if (objectValue(config,"baseURL") || objectValue(config,"allowAbsoluteUrls")
          || propertyWasWritten(args[0], addressOptions)) return;
      method = symbol(objectValue(config,"method"), fn, new Set());
      target = symbol(objectValue(config,"url"), fn, new Set());
    }
    if (base && method && target) result.push({
      base, method, target, setup:point(creation), request:request?.request ?? point(path)
    });
  });
  return result.length === 1 ? result[0] : null;
}

const bundleExports = [], bundleCalls = [];
const wrapperCache = new Map();
const bundleLimit = 3000;
let bundleLimited = false;
function bundleReference(path) {
  const callee = path.get("callee");
  if (!callee.isMemberExpression({computed:false}) && !callee.isSequenceExpression()) return;
  const args = path.get("arguments");
  if (!args.length) return;
  if (bundleExports.length + bundleCalls.length >= bundleLimit) {
    bundleLimited = true;
    return;
  }
  if (member(callee,"s") && args[0].isArrayExpression()) {
    const factory = turbopackFactory(path);
    if (path.getFunctionParent() !== factory || !runtimeMethod(callee,"s",factory)) return;
    const ids = factoryIds(factory);
    const id = args[1]?.isNumericLiteral() ? args[1].node.value : ids.length === 1 ? ids[0] : null;
    if (!ids.includes(id)) return;
    const entries = args[0].get("elements");
    for (let i = 0; i + 1 < entries.length && bundleExports.length < bundleLimit;) {
      const key = entries[i++];
      const descriptor = entries[i++];
      if (!key.isStringLiteral()) break;
      const definition = descriptor.isNumericLiteral({value:0}) ? localFunction(entries[i++]) : null;
      let summary = null;
      if (definition) {
        if (!wrapperCache.has(definition.node)) wrapperCache.set(definition.node, wrapper(definition));
        summary = wrapperCache.get(definition.node);
      }
      bundleExports.push({module:id, name:key.node.value, definition:point(key), summary});
    }
    if (bundleExports.length + bundleCalls.length >= bundleLimit) bundleLimited = true;
    return;
  }
  const sequence = callee.isSequenceExpression() ? callee.get("expressions") : null;
  const memberPath = sequence?.length === 2 && sequence[0].isNumericLiteral({value:0}) ? sequence[1] : callee;
  if (!memberPath.isMemberExpression({computed:false}) || !memberPath.get("property").isIdentifier()) return;
  const imported = stableValue(memberPath.get("object"));
  if (!imported?.isCallExpression() || !member(imported.get("callee"),"i")) return;
  const importedModule = imported.get("arguments")[0];
  if (!importedModule?.isNumericLiteral() || !Number.isSafeInteger(importedModule.node.value)) return;
  const factory = turbopackFactory(imported);
  if (!runtimeMethod(imported.get("callee"),"i",factory) || args.some(arg => arg.isSpreadElement())) return;
  const values = args.slice(0, 8).map(arg => symbol(arg,path.getFunctionParent(),new Set()));
  // Keep candidates that provide at least a method or a URL component.
  if (!values.some(arg => arg?.value && (methods.has(arg.value.toUpperCase()) || /^(https?:\/\/|\/)/.test(arg.value)))) return;
  bundleCalls.push({
    module:importedModule.node.value, name:memberPath.node.property.name, ...point(path), arguments:values
  });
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

const calls=[], edges=[], strings=[], seenFunctions=new Map();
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
if (input.bundleOnly) {
  if (scanBundle) traverse(ast, {CallExpression:bundleReference});
  process.stdout.write(JSON.stringify({status:"OK",
    bundle:{exports:bundleExports,calls:bundleCalls,limited:bundleLimited}}, stringEncoding));
  process.exit(0);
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
  JSXAttribute(path) {
    const node=path.node;
    const value=node.value;
    if (path.parent.name?.name==="a" && node.name.name==="href") {
      add(path,"navigation",null,boundLiteral(path,value?.expression||value));
    }
  },
  CallExpression(path) {
    if (scanBundle) bundleReference(path);
    const n=path.node, c=n.callee, d=dotted(c), [a,b]=n.arguments;
    if (["location.assign","location.replace","window.location.assign","window.location.replace"].includes(d)) {
      return add(path,"navigation",null,boundLiteral(path,a));
    }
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
const output = {status:"OK", functions:[...seenFunctions.values()], edges, calls:[...calls,...comments],
  ...(input.strings ? {strings,stringsLimited,callsLimited:calls.length>=5000,
    bundle:{exports:bundleExports,calls:bundleCalls,limited:bundleLimited}} : {})};
// 유효한 문자 쌍은 유지하고 JS 문자열의 짝 없는 UTF-16 코드 단위는 문자 그대로 표시한다.
function stringEncoding(_key, value) {
  return typeof value === "string" ? value.replace(/[\uD800-\uDFFF]/gu,
    char => "\\u" + char.charCodeAt(0).toString(16).padStart(4, "0")) : value;
}
process.stdout.write(JSON.stringify(output, input.strings ? stringEncoding : null));
