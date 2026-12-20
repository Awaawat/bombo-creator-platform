import { createInterface } from 'node:readline';
import { createCreatorHttpServer } from '../bombo/agent-service/dist/server.js';
import { createCreatorAgent, generateCopywritingTurn } from '../bombo/agent-service/dist/creator-agent.js';

const apiBaseUrl = process.argv[2];
if (!apiBaseUrl) throw new Error('FastAPI base URL argument is required');
const serviceSecret = 'isolated-e2e-service-secret';
const serious = {
  classification: 'serious', conflict: true, expression_only_adjustment_possible: false,
  preserved_intent: '探索新方向', expression_adjustments: [], required_changes: ['主题'],
  conflict_reason: '必须改变主题', risks: ['可能影响受众理解'],
};
const ordinary = {
  classification: 'none', conflict: false, expression_only_adjustment_possible: true,
  preserved_intent: '帮助创作者', expression_adjustments: [], required_changes: [],
  conflict_reason: '无冲突', risks: ['仍需人工复核'],
};
const cardOutput = JSON.stringify({ topics: [0, 1, 2].map((index) => ({
  title: `Fake topic ${index}`, audience: '创作者', angle: '具体步骤', strategy_reason: '依据账号价值',
  variable: '开头方式', hypothesis: '降低理解成本', risk: '样本有限', core_value_index: 0, reference_indices: [],
})) });
let writingCalls = 0;
let prompts = 0;
let generationCalls = 0;
const runtime = { getModel: (provider, id) => provider === 'fake' && id === 'integration' ? { provider, id } : undefined };
const server = createCreatorHttpServer({
  serviceSecret, apiBaseUrl, provider: 'fake', modelId: 'integration', apiKey: 'isolated-fake-key',
  createCopywritingTurn: options => generateCopywritingTurn({
    ...options, modelRuntime: runtime,
    createSession: async config => ({
      subscribe(listener) { this.listener = listener; }, dispose() {},
      async prompt(prompt) {
        writingCalls++;
        if (config.noTools !== 'all' || !['真实价值','Fake topic 1','自定义结构','创作要求'].every(s => prompt.includes(s))) throw Error('Missing writing context');
        if (writingCalls === 2 && !prompt.includes('稿'.repeat(20000))) throw Error('Missing previous draft');
        const draft = { title:`候选 ${writingCalls}`, body:writingCalls === 1 ? '稿'.repeat(20000) : '修改后的故事', hashtags:['故事'] };
        this.listener({type:'message_end', message:{role:'assistant',stopReason:'stop',content:[{type:'text',text:JSON.stringify(draft)}]}});
      },
    }),
  }),
  createAgent: (options) => createCreatorAgent({
    ...options, modelRuntime: runtime,
    createSession: async (config) => ({
      config, subscribe(listener) { this.listener = listener; },
      async prompt(promptText) {
        prompts += 1;
        if (!promptText.includes('真实价值') || !promptText.includes('strategy_version')) throw new Error('Fake model did not receive the FastAPI strategy context');
        let output;
        if (promptText.includes('评估想法与账户策略冲突')) output = JSON.stringify(promptText.includes('跨界定位想法') ? serious : ordinary);
        else {
          if (!promptText.includes('72小时基线')) throw new Error('Fake model did not receive the FastAPI baseline context');
          generationCalls += 1;
          output = cardOutput;
        }
        this.listener({ type: 'message_end', message: { role: 'assistant', stopReason: 'stop', content: [{ type: 'text', text: output }] } });
        this.listener({ type: 'agent_end' });
      }, dispose() {},
    }),
  }),
});
await new Promise((resolve, reject) => {
  server.once('error', reject);
  server.listen(0, '127.0.0.1', resolve);
});
const address = server.address();
if (!address || typeof address === 'string') throw new Error('Unexpected Node HTTP address');
const endpoint = { url: `http://127.0.0.1:${address.port}/internal/topics`, serviceSecret };
console.log(`BOMBO_NODE_READY ${JSON.stringify(endpoint)}`);
let shuttingDown = false;
const shutdown = () => {
  if (shuttingDown) return;
  shuttingDown = true;
  control.close();
  server.close(() => process.exit(0));
};
const control = createInterface({ input: process.stdin });
control.on('line', (line) => {
  if (line === 'stats') {
    process.stdout.write(`BOMBO_NODE_STATS ${JSON.stringify({ prompts, generationCalls, writingCalls })}\n`);
  } else if (line === 'shutdown') {
    shutdown();
  }
});
process.once('SIGTERM', shutdown);
process.once('SIGINT', shutdown);
await new Promise(() => {});
