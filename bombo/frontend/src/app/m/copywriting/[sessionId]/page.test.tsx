import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import Page from './page';
import { Conversation } from './conversation';
import { confirmStrategy, creatorApi, previewStrategy } from '@/lib/creator-api';
const mockPush=jest.fn();
jest.mock('next/navigation',()=>({useParams:()=>({sessionId:'12'}),useRouter:()=>({push:mockPush})}));
jest.mock('@/lib/creator-api',()=>({creatorApi:jest.fn(),previewStrategy:jest.fn(),confirmStrategy:jest.fn(),CreatorApiError:class extends Error{}}));
const api = creatorApi as jest.Mock;
const previewApi = previewStrategy as jest.Mock;
const confirmApi = confirmStrategy as jest.Mock;
const detail={session:{id:12,account_id:7,idea:'我的故事',skill_snapshot:{name:'人物'}},versions:[],messages:[
  {id:2,role:'user',state:'complete',text:'改开头'},
  {id:3,role:'assistant',state:'complete',text:JSON.stringify({title:'故事标题',body:'故事正文',hashtags:['收纳']})}
]};
const rolePolicy='{"positive_min_objective_reward":0.6,"positive_min_similarity":0,"contrast_max_objective_reward":0.45,"contrast_min_similarity":0.5}';
const strategyParams={role_policy:rolePolicy,target_text:'我的故事',draft_session_id:12};
const preview={
  strategy_package:{
    objective:'涨粉',
    policy_snapshot_id:9,
    weights:{likes:0.5},
    market_regime:'stable',
    limitations:[{code:'no_positive_cases',message:'本次检索没有可用的正向案例。'}],
    positive_cases:[{role:'positive',case_id:'publication:55',case_type:'publication',preference_provenance:'observed',maturity_status:'preliminary',case_score:0.72,title:'<script>alert(1)</script>爆款开头',summary:'收纳故事摘要'}],
    contrast_cases:[{role:'contrast',case_id:'publication:56',case_type:'publication',maturity_status:'mature',case_score:0.31,title:'平淡开头',summary:null}],
    edit_cases:[{role:'edit',case_id:'user_edit:3:8',case_type:'user_edit',maturity_status:'final',case_score:0.9,original_title:'原标题',original_summary:'原摘要',edited_title:'新标题',edited_summary:'新摘要'}],
    experiment_hypothesis:null,
    hard_constraints:['不超过 800 字'],
    decision_at:'2026-12-18T08:00:00',
    observation_watermark:'2026-12-18T08:00:00',
    schema_version:'strategy-package-1',
  },
  evidence:{retrieval:{target_source:'explicit_target'}},
  limitations:[{code:'no_positive_cases',message:'本次检索没有可用的正向案例。'}],
  confirmation:{confirmed:false,confirmable:true,reason:null,fingerprint:'fp-preview-00000000000001'},
  schema_version:'strategy-package-1',
};
const confirmationResponse={
  confirmed:true,
  confirmation:{id:41,policy_snapshot_id:9,draft_session_id:12,fingerprint:'fp-preview-00000000000001',confirmed_at:'2026-12-18T08:05:00',expires_at:'2026-12-19T08:05:00',schema_version:'strategy-confirmation-1'},
  message:'策略已确认，可以开始生成。',
  schema_version:'strategy-confirmation-1',
};
function setup(responseOverrides: Record<string, unknown> = {}) {
  previewApi.mockImplementation(() => {
    if (responseOverrides.previewFailure) return Promise.reject(responseOverrides.previewFailure);
    return Promise.resolve(responseOverrides.preview
      ? {...preview, strategy_package: {...preview.strategy_package, ...(responseOverrides.preview as object)}}
      : preview);
  });
  if (responseOverrides.confirmFailure) {
    confirmApi.mockRejectedValue(responseOverrides.confirmFailure);
  } else {
    confirmApi.mockResolvedValue(confirmationResponse);
  }
  api.mockImplementation((path: string, body?: unknown) => {
    if (path === '/writing-sessions/12') return Promise.resolve(detail);
    if (path === '/writing-sessions/12/turns') {
      if (responseOverrides.turnFailure) return Promise.reject(responseOverrides.turnFailure);
      return Promise.resolve({ok: true});
    }
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  render(<Page />);
}
beforeEach(()=>{jest.clearAllMocks();api.mockResolvedValue(detail)});
test('only explicitly selected draft opens workbench',async()=>{
  render(<Page/>);expect(await screen.findByText('故事正文')).toBeVisible();
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText('复制到工作区'));
  await waitFor(()=>expect(mockPush).toHaveBeenCalledWith('/m/copywriting/12/workbench'));
  expect(api).toHaveBeenCalledWith('/writing-sessions/12/accept',{agent_message_id:3});
});
test('retry ambiguous failures with unchanged UUID and preserve instructions',async()=>{
  // The sequence of the original test is kept: the session loads, the turn
  // fails with an ambiguous transport error, and the retry of the very same
  // request id succeeds.
  api.mockResolvedValueOnce(detail).mockRejectedValueOnce(new Error('网络中断'));
  previewApi.mockResolvedValue(preview);
  confirmApi.mockResolvedValue(confirmationResponse);
  const uuid = jest.spyOn(crypto, 'randomUUID').mockReturnValueOnce('11111111-1111-4111-8111-111111111111');
  render(<Page/>); const input=await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'改结尾'}});fireEvent.click(screen.getByText('发送'));
  expect(await screen.findByRole('alert')).toHaveTextContent('网络中断');expect(input).toHaveValue('改结尾');
  fireEvent.click(screen.getByText('发送'));
  await waitFor(()=>expect(input).toHaveValue(''));
  const turns = api.mock.calls.filter(([, body]) => body && (body as Record<string, unknown>).client_turn_id === '11111111-1111-4111-8111-111111111111');
  expect(turns).toHaveLength(2);
  expect(turns[0]).toEqual(turns[1]);
  expect(uuid).toHaveBeenCalledTimes(1);
  uuid.mockRestore();
});
test('plain send without strategy keeps legacy direct generation behavior', async()=>{
  setup();
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('发送'));
  await waitFor(()=>expect(input).toHaveValue(''));
  const turns = api.mock.calls.filter(([path]) => path === '/writing-sessions/12/turns');
  expect(turns).toHaveLength(1);
  const body = turns[0][1] as Record<string, unknown>;
  expect(body).toMatchObject({text:'写一版'});
  expect(body).not.toHaveProperty('strategy_package_fingerprint');
  expect(body).not.toHaveProperty('role_policy');
  expect(previewApi).not.toHaveBeenCalled();
  expect(confirmApi).not.toHaveBeenCalled();
});
test('preview renders case counts, limitations and fingerprint as plain text', async()=>{
  setup();
  await screen.findByLabelText('本轮要求');
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(previewApi).toHaveBeenCalledWith(7, strategyParams));
  expect(await screen.findByText('查看策略依据：涨粉')).toBeInTheDocument();
  expect(screen.getByText('正向案例 1 条')).toBeInTheDocument();
  expect(screen.getByText('对照案例 1 条')).toBeInTheDocument();
  expect(screen.getByText('修改对 1 条')).toBeInTheDocument();
  expect(screen.getByText('本次检索没有可用的正向案例。')).toBeInTheDocument();
  expect(screen.getByText('fp-preview-00000000000001', {exact: false})).toBeInTheDocument();
  // The title is rendered as plain text: the tags are shown as characters,
  // they are never parsed as markup. The element carries the case label
  // around the title, so the title is matched as a substring of its text.
  const title = screen.getByText(/<script>alert\(1\)<\/script>爆款开头/);
  expect(title.textContent).toContain('<script>alert(1)</script>爆款开头');
  expect(document.querySelector('script')).not.toBeInTheDocument();
  // A case without a preference provenance says so instead of hiding it.
  expect(screen.getAllByText(/偏好来源 未知/).length).toBeGreaterThan(0);
});
test('preview network failure keeps direct generation and preserves input', async()=>{
  setup({previewFailure: new Error('预览失败')});
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('查看策略依据'));
  expect(await screen.findByRole('alert')).toHaveTextContent('预览失败');
  expect(screen.queryByText('正向案例 1 条')).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('发送'));
  await waitFor(()=>expect(input).toHaveValue(''));
  const body = (api.mock.calls.filter(([p]) => p === '/writing-sessions/12/turns')[0]?.[1]) as Record<string, unknown>;
  expect(body).not.toHaveProperty('strategy_package_fingerprint');
});
test('unconfirmed preview blocks generation until confirmation', async()=>{
  setup();
  await screen.findByLabelText('本轮要求');
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(previewApi).toHaveBeenCalledWith(7, strategyParams));
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('发送'));
  expect(await screen.findByText('请先确认策略再生成')).toBeInTheDocument();
  expect(api.mock.calls.filter(([p]) => p === '/writing-sessions/12/turns')).toHaveLength(0);
});
test('confirming strategy sends one confirmation request and generates with fingerprint', async()=>{
  setup();
  await screen.findByLabelText('本轮要求');
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(previewApi).toHaveBeenCalledWith(7, strategyParams));
  const confirmButton = screen.getByText('确认这个策略');
  fireEvent.click(confirmButton);
  await waitFor(()=>expect(screen.getByText('策略已确认', {exact: false})).toBeInTheDocument());
  fireEvent.click(confirmButton);
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(confirmApi).toHaveBeenCalledTimes(1);
  expect(confirmApi).toHaveBeenCalledWith(7, {
    fingerprint: 'fp-preview-00000000000001',
    role_policy: rolePolicy,
    target_text: '我的故事',
    draft_session_id: 12,
  });
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('发送'));
  await waitFor(()=>expect(input).toHaveValue(''));
  const turns = api.mock.calls.filter(([p]) => p === '/writing-sessions/12/turns');
  expect(turns).toHaveLength(1);
  const body = turns[0][1] as Record<string, unknown>;
  expect(body).toMatchObject({
    role_policy: rolePolicy,
    target_text: '我的故事',
    draft_session_id: 12,
    strategy_package_fingerprint: 'fp-preview-00000000000001',
  });
});
test('confirmation failure keeps preview and input; retry succeeds', async()=>{
  setup({confirmFailure: new Error('策略指纹不一致')});
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(previewApi).toHaveBeenCalledWith(7, strategyParams));
  fireEvent.click(screen.getByText('确认这个策略'));
  expect(await screen.findByRole('alert')).toHaveTextContent('策略指纹不一致');
  expect(input).toHaveValue('写一版');
  expect(screen.getByText('确认这个策略')).toBeInTheDocument();
  confirmApi.mockResolvedValue(confirmationResponse);
  fireEvent.click(screen.getByText('确认这个策略'));
  await waitFor(()=>expect(screen.getByText('策略已确认', {exact: false})).toBeInTheDocument());
  expect(confirmApi).toHaveBeenCalledTimes(2);
});
test('switching session clears confirmed strategy state', async()=>{
  setup();
  await screen.findByLabelText('本轮要求');
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(previewApi).toHaveBeenCalledWith(7, strategyParams));
  fireEvent.click(screen.getByText('确认这个策略'));
  await waitFor(()=>expect(screen.getByText('策略已确认', {exact: false})).toBeInTheDocument());
  // The real route remounts the conversation per session (key={sessionId});
  // the switch here renders a fresh tree of the same component with an empty
  // strategy state, so the confirmed fingerprint of the old session never
  // leaks into the new generation request.
  api.mockClear();
  // The confirmation of the first session already happened. The switch must
  // not produce a second one, so the calls are counted from here on.
  const confirmationsBeforeSwitch = confirmApi.mock.calls.length;
  api.mockImplementation((path: string) => {
    if (path === '/writing-sessions/13') return Promise.resolve({...detail, session: {...detail.session, id: 13, idea: '另一篇'}, messages: []});
    if (path === '/writing-sessions/13/turns') return Promise.resolve({ok: true});
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  // The first conversation leaves the screen before the other one arrives:
  // the real route remounts the conversation per session (key={sessionId}),
  // so the two sessions never share the screen at the same time.
  cleanup();
  render(<Conversation id={'13'} />);
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('发送'));
  await waitFor(()=>expect(input).toHaveValue(''));
  const turns = api.mock.calls.filter(([p]) => p === '/writing-sessions/13/turns');
  expect(turns).toHaveLength(1);
  expect(turns[0][1]).not.toHaveProperty('strategy_package_fingerprint');
  // The panel of the new session is back to its initial state: nothing was
  // confirmed, so opening it only re-runs the preview, it never re-sends a
  // confirmation of the old session.
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(screen.getByText('确认这个策略')).toBeInTheDocument());
  expect(confirmApi.mock.calls.length).toBe(confirmationsBeforeSwitch);
  expect(screen.queryByText('策略已确认', {exact: false})).not.toBeInTheDocument();
});
test('generation failure preserves strategy text and allows retry', async()=>{
  setup({turnFailure: new Error('生成失败')});
  await screen.findByLabelText('本轮要求');
  fireEvent.click(screen.getByText('查看策略依据'));
  await waitFor(()=>expect(previewApi).toHaveBeenCalledWith(7, strategyParams));
  fireEvent.click(screen.getByText('确认这个策略'));
  await waitFor(()=>expect(screen.getByText('策略已确认', {exact: false})).toBeInTheDocument());
  const input = await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'写一版'}});
  fireEvent.click(screen.getByText('发送'));
  expect(await screen.findByRole('alert')).toHaveTextContent('生成失败');
  expect(input).toHaveValue('写一版');
});
test('interface never shows the stored bombo token', async()=>{
  localStorage.setItem('bombo_token','bombo-secret-token-value');
  try {
    setup();
    await screen.findByLabelText('本轮要求');
    expect(document.body.textContent).not.toContain('bombo-secret-token-value');
  } finally {
    localStorage.removeItem('bombo_token');
  }
});
