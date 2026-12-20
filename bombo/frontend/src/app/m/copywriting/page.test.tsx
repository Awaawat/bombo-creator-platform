import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import Page from './page';
import { creatorApi } from '@/lib/creator-api';
const mockPush = jest.fn();
jest.mock('next/navigation', () => ({useRouter:()=>({push:mockPush})}));
jest.mock('@/lib/creator-api', () => ({creatorApi:jest.fn()}));
const api = creatorApi as jest.Mock;
beforeEach(()=>{
  jest.clearAllMocks();
  window.history.replaceState({},'', '/m/copywriting');
  api.mockImplementation(async (path:string) => {
    if(path==='/accounts') return {accounts:[{id:1,display_name:'甲'},{id:2,display_name:'乙'}]};
    if(path==='/writing-skills') return {skills:[{id:7,name:'故事',owner_user_id:1}]};
    if(path==='/writing-sessions') return {session:{id:12}};
    if(path==='/topic-batches/8?index=0') return {idea:'用这个原始想法',topic:{title:'已保存题卡'}};
    return {sessions:[]};
  });
});
test('direct creation omits skill and source, resets idea and choice on account change',async()=>{
  render(<Page/>);
  const input=await screen.findByLabelText('创作想法');
  fireEvent.change(input,{target:{value:'甲的想法'}});
  fireEvent.change(screen.getByLabelText('写作 Skill'),{target:{value:'7'}});
  fireEvent.change(screen.getByLabelText('创作账号'),{target:{value:'2'}});
  expect(input).toHaveValue('');
  expect(screen.getByLabelText('写作 Skill')).toHaveValue('');
  expect(screen.getByText('开始对话')).toBeDisabled();
  fireEvent.change(input,{target:{value:'乙的故事'}});
  fireEvent.click(screen.getByText('开始对话'));
  await waitFor(()=>expect(mockPush).toHaveBeenCalledWith('/m/copywriting/12'));
  expect(api).toHaveBeenCalledWith('/writing-sessions',{account_id:2,idea:'乙的故事'});
});
test('topic link pre-fills editable original idea and explicit skill binds to selected account', async()=>{
  window.history.replaceState({},'', '/m/copywriting?account=2&batch=8&index=0');
  render(<Page/>);
  const idea = await screen.findByLabelText('创作想法');
  await waitFor(()=>expect(idea).toHaveValue('用这个原始想法'));
  expect(api).toHaveBeenCalledWith('/topic-batches/8?index=0');
  fireEvent.change(idea,{target:{value:'用户补充后的创作想法'}});
  fireEvent.change(screen.getByLabelText('写作 Skill'),{target:{value:'7'}});
  fireEvent.click(screen.getByText('开始对话'));
  await waitFor(()=>expect(api).toHaveBeenCalledWith('/writing-sessions',{account_id:2,idea:'用户补充后的创作想法',skill_id:7,source_batch_id:8,source_topic_index:0}));
});
test('no accounts prompts setup',async()=>{
  api.mockResolvedValueOnce({accounts:[]});render(<Page/>);
  expect(await screen.findByText('添加创作账号')).toBeInTheDocument();
});
