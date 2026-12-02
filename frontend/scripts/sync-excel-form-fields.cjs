// Extract creation field labels from JSX and connect them to the API payloads.
const ts = require('typescript')
const fs = require('node:fs')
const path = require('node:path')
const root = path.resolve(__dirname, '..', '..')
const src = path.join(root, 'frontend', 'src')
function files(dir) { return fs.readdirSync(dir,{withFileTypes:true}).flatMap(e=>e.isDirectory()?files(path.join(dir,e.name)):[path.join(dir,e.name)]) }
function parse(file) { return ts.createSourceFile(file,fs.readFileSync(file,'utf8'),ts.ScriptTarget.Latest,true,file.endsWith('tsx')?ts.ScriptKind.TSX:ts.ScriptKind.TS) }
function walk(node,fn) { fn(node); ts.forEachChild(node,n=>walk(n,fn)) }
function normalize(value) { return value.replace(/\{[^}]*\}/g,'{}').split('?')[0] }
const sourceFiles = files(src).filter(f=>/\.tsx?$/.test(f))
const program = ts.createProgram(sourceFiles,{jsx:ts.JsxEmit.Preserve,target:ts.ScriptTarget.ESNext,allowJs:false,noEmit:true})
const checker = program.getTypeChecker()
function stateId(identifier) {
 const symbol=checker.getSymbolAtLocation(identifier)
 const declaration=symbol?.valueDeclaration || symbol?.declarations?.[0]
 return declaration ? declaration.getSourceFile().fileName+':'+declaration.pos : null
}
const methods = {}
walk(parse(path.join(src,'api.ts')),node=>{
 if(!ts.isPropertyAssignment(node)) return
 const name=node.name.getText().replace(/['"]/g,'')
 const text=node.initializer.getText()
 if(!/method:\s*['"]POST['"]/.test(text))return
 const match=text.match(/req\((['"`])([^\n]*?)\1/)
 if(match) methods[name]=normalize(match[2].replace(/\$\{[^}]*\}/g,'{}'))
})
methods.saveCampusBuilding='/campus-facilities/buildings'
methods.saveCampusRoom='/campus-facilities/buildings/{}/rooms'
const output={}
for(const file of sourceFiles.filter(f=>f.endsWith('.tsx'))) {
 const tree=program.getSourceFile(file), states={}
 function attrs(node) { return node.attributes?.properties || [] }
 function attribute(node,name) { return attrs(node).find(a=>a.name?.getText()===name) }
 function textLabel(node) {
  for(let parent=node.parent;parent;parent=parent.parent) {
   if(ts.isJsxElement(parent)) {
    const tag=parent.openingElement.tagName.getText()
    if(tag==='Field') { const label=attribute(parent.openingElement,'label')?.initializer; if(label&&ts.isStringLiteral(label))return label.text }
    if(tag==='label')return parent.children.filter(ts.isJsxText).map(c=>c.text).join(' ').replace(/\*/g,'').replace(/\s+/g,' ').trim()
    if(attribute(parent.openingElement,'className')?.initializer?.getText().includes('form-row')) {
     const label=parent.children.find(c=>ts.isJsxElement(c)&&c.openingElement.tagName.getText()==='label')
     if(label)return label.children.filter(ts.isJsxText).map(c=>c.text).join(' ').replace(/\*/g,'').trim()
    }
   }
  }
  return ''
 }
 walk(tree,node=>{
  if(!ts.isJsxSelfClosingElement(node)&&!ts.isJsxOpeningElement(node))return
  if(!['input','select','textarea'].includes(node.tagName.getText())||attribute(node,'readOnly'))return
  const val=attribute(node,'value')?.initializer?.getText()||''
  const match=val.match(/\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)/)
  const label=textLabel(node)
  if(!match||!label)return
  const [_,stateName,key]=match
  let identifier
  const valueNode=attribute(node,'value')?.initializer
  if(valueNode)walk(valueNode,child=>{if(!identifier&&ts.isPropertyAccessExpression(child)&&ts.isIdentifier(child.expression)&&child.expression.text===stateName&&child.name.text===key)identifier=child.expression})
  const state=identifier&&stateId(identifier)
  if(!state)return
  ;(states[state] ||= {})[key]={label,required:!!attribute(node,'required'),source:path.relative(root,file).replace(/\\/g,'/')}
 })
 walk(tree,node=>{
  if(!ts.isCallExpression(node)||!ts.isPropertyAccessExpression(node.expression)||node.expression.expression.getText()!=='api')return
  const route=methods[node.expression.name.text]
  if(!route)return
  const fields={}
  function payload(arg,prefix='') {
   if(ts.isIdentifier(arg)&&states[stateId(arg)]) {for(const [key,value]of Object.entries(states[stateId(arg)]))fields[prefix+key]=value;return}
   if(ts.isObjectLiteralExpression(arg))for(const prop of arg.properties){
    if(ts.isSpreadAssignment(prop))payload(prop.expression,prefix)
    else if(ts.isPropertyAssignment(prop)) {
     const key=prop.name.getText().replace(/['"]/g,'')
     if(ts.isObjectLiteralExpression(prop.initializer))payload(prop.initializer,prefix+key+'.')
     else if(ts.isPropertyAccessExpression(prop.initializer)) {
      const field=states[stateId(prop.initializer.expression)]?.[prop.initializer.name.text]
      if(field)fields[prefix+key]=field
     }
    }
   }
  }
  node.arguments.forEach(arg=>payload(arg))
  if(!Object.keys(fields).length)return
  const record=output[route] ||= {fields:{},sources:[]}
  Object.assign(record.fields,fields)
  const source=path.relative(root,file).replace(/\\/g,'/')
  if(!record.sources.includes(source))record.sources.push(source)
 })
}
fs.writeFileSync(path.join(root,'backend','excel_form_fields.json'),JSON.stringify(output,null,2)+'\n')
console.log(`Extracted JSX field labels for ${Object.keys(output).length} creation API paths`)
