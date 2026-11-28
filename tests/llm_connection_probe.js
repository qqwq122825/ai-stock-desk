const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(process.argv[2],'utf8');
const script=html.slice(html.indexOf('async function saveCfg('),html.indexOf('let WXT=null;'));
const msg={innerHTML:''};let changed=true,tests=0;
const context=vm.createContext({document:{querySelectorAll:s=>s==='[data-sec]'?[{dataset:{sec:'ai',k:'llm_api_key'},value:'******',type:'password'}]:[],querySelector:()=>null},
 $:s=>s==='#llm_test_msg'?msg:{checked:true},ACCT:'paper',viewEpoch:1,
 esc:x=>String(x).replaceAll('<','&lt;').replaceAll('>','&gt;'),toast(){},status(){},
 post:async(path)=>path==='/api/config'?{llm_test_required:changed}:(tests++,{ok:false,message:'<script>',results:[{model:'<img>',message:'<bad>',code:402,ms:1}]})});
vm.runInContext(script,context);
(async()=>{
 await vm.runInContext('saveCfg()',context);assert.equal(tests,1);
 changed=false;await vm.runInContext('saveCfg()',context);assert.equal(tests,1);
 await vm.runInContext('saveCfg(true)',context);assert.equal(tests,2);
 assert(!msg.innerHTML.includes('<script>'));assert(msg.innerHTML.includes('&lt;script&gt;'));
 console.log('LLM_SAVE_AUTO_TEST=true');console.log('LLM_RESULT_ESCAPED=true');
})().catch(e=>{console.error(e);process.exitCode=1});
