/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
import http from 'node:http';
const html = `<!doctype html><meta charset="utf-8"><title>合成 E2E 演示，非 BKLog 产品</title>
<button id="origin">Origin</button><button id="table">Table</button>
<label><input id="line" type="checkbox">行号</label><label><input id="wrap" type="checkbox">换行</label>
<label><input id="json" type="checkbox">JSON</label><button id="expand">Expand</button>
<div id="log" hidden data-mode="origin"><span>synthetic log</span><span id="json-value"></span><div id="details" hidden></div></div>
<input id="name"><button id="save">提交验证</button><span id="error"></span>
<script>
const q=id=>document.getElementById(id);
fetch('/api/logs?index_id=synthetic').then(r=>r.json()).then(data=>{
 const log=data.logs[0];q('log').hidden=false;
 q('table').onclick=()=>q('log').dataset.mode='table';q('origin').onclick=()=>q('log').dataset.mode='origin';
 q('wrap').onchange=()=>q('log').dataset.wrap=String(q('wrap').checked);
 q('json').onchange=()=>q('json-value').textContent=q('json').checked?log.json.child.value:'';
 q('expand').onclick=()=>{q('details').hidden=!q('details').hidden;q('details').textContent=log.dateNano;};
});
q('save').onclick=async()=>{const r=await fetch('/api/collection/validate',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({name:q('name').value})});q('error').textContent=(await r.json()).message;};
</script>`;
http.createServer((req,res)=>{if(req.url.startsWith('/api/')){res.writeHead(501);res.end('API must be mocked');return;}res.setHeader('content-type','text/html; charset=utf-8');res.end(html);}).listen(18111,'127.0.0.1',()=>console.log('Synthetic demo http://127.0.0.1:18111'));
