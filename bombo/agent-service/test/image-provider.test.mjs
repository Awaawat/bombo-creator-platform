import assert from 'node:assert/strict';
import test from 'node:test';
import {getImageProvider} from '../dist/image-provider.js';

const request = {referenceImageUrls:['http://minio:9000/a','http://minio:9000/b'],prompts:['first','second'],aspectRatio:'3:4',provider:'openai',modelId:'gpt-image-1',apiKey:'synthetic-key'};

test('edits each image with only its corresponding reference and propagates cancellation', async () => {
  const controller = new AbortController();
  const received = [];
  const output = await getImageProvider('openai').generate({...request,signal:controller.signal}, async (url, options) => {
    if (url.startsWith('http://minio:9000/')) {
      assert.equal(options.signal,controller.signal);
      assert.equal(options.headers?.Authorization,undefined);
      return new Response(url.endsWith('/a') ? 'reference-A' : 'reference-B',{headers:{'content-type':'image/jpeg'}});
    }
    assert.equal(url,'https://api.openai.com/v1/images/edits');
    assert.equal(options.signal,controller.signal);
    assert.equal(options.headers.Authorization,'Bearer synthetic-key');
    const form=options.body;
    received.push([form.get('prompt'),await form.get('image[]').text()]);
    return Response.json({data:[{b64_json:Buffer.from('generated').toString('base64')}]});
  });
  assert.deepEqual(received,[['first','reference-A'],['second','reference-B']]);
  assert.equal(output.length,2);
});

test('rejects mismatched inputs before sending any paid request', async () => {
  let calls=0;
  await assert.rejects(getImageProvider('openai').generate({...request,prompts:['one']},async()=>{calls++;throw Error('must not run')}));
  assert.equal(calls,0);
});

test('reference download failure stops generation and never exposes upstream response bodies',async()=>{
  let paid=0;
  await assert.rejects(getImageProvider('openai').generate(request,async url=>{
    if(url.includes('api.openai.com')) paid++;
    return new Response('private-error-content',{status:403});
  }),error=>!error.message.includes('private-error-content'));
  assert.equal(paid,0);
});
