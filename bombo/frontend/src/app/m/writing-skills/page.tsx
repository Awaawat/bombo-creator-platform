"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { creatorApi, WritingSkill } from "@/lib/creator-api";

type SkillForm = { id?: number; version?: number; name: string; description: string; instruction: string };
const empty: SkillForm = { name: "", description: "", instruction: "" };
const input = "mt-1 w-full rounded border border-gray-300 p-2 text-sm";

export default function WritingSkillsPage() {
  const [skills, setSkills] = useState<WritingSkill[]>([]);
  const [form, setForm] = useState<SkillForm | null>(null);
  const [archiveTarget, setArchiveTarget] = useState<WritingSkill | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");

  async function load() {
    setLoading(true);
    setError("");
    try { setSkills((await creatorApi<{ skills: WritingSkill[] }>("/writing-skills")).skills); }
    catch (reason) { setError((reason as Error).message || "暂时无法读取写作 Skill"); }
    finally { setLoading(false); }
  }
  useEffect(() => { void load(); }, []);

  function edit(skill?: WritingSkill) {
    setError("");
    setStatus("");
    setForm(skill ? { id: skill.id, version: skill.version, name: skill.name,
      description: skill.description, instruction: skill.instruction } : { ...empty });
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!form || busy) return;
    setBusy(true);
    setError("");
    setStatus("");
    try {
      const body = { name: form.name.trim(), description: form.description.trim(), instruction: form.instruction.trim() };
      const response = form.id
        ? await creatorApi<{ skill: WritingSkill }>(`/writing-skills/${form.id}`, { ...body, expected_version: form.version }, "PUT")
        : await creatorApi<{ skill: WritingSkill }>("/writing-skills", body);
      setSkills(current => form.id ? current.map(skill => skill.id === response.skill.id ? response.skill : skill)
        : [...current, response.skill]);
      setStatus(form.id ? "已保存新 Skill 版本。" : "已添加私人 Skill。每篇创作时可以单独选择。");
      setForm(null);
    } catch (reason) { setError((reason as Error).message || "保存 Skill 失败，请检查后重试。"); }
    finally { setBusy(false); }
  }
  async function archive() {
    if (!archiveTarget || busy) return;
    setBusy(true);
    setError("");
    try {
      const response = await creatorApi<{ skill: WritingSkill }>(`/writing-skills/${archiveTarget.id}/archive`, {}, "POST");
      setSkills(current => current.filter(skill => skill.id !== response.skill.id));
      setStatus(`已归档“${archiveTarget.name}”，历史文稿保留原 Skill 快照。`);
      setArchiveTarget(null);
    } catch (reason) { setError((reason as Error).message || "归档失败，请重试。"); }
    finally { setBusy(false); }
  }

  const builtin = skills.filter(skill => skill.owner_user_id === null);
  const personal = skills.filter(skill => skill.owner_user_id !== null);
  return <main className="space-y-4 p-4 pb-20 text-gray-900">
    <Link href="/m/profile" className="text-sm text-violet-700">返回我的</Link>
    <h1 className="text-xl font-bold">写作 Skills</h1>
    <p className="text-sm text-gray-600">Skill 是可长期复用的写作规则。每篇文案单独选择；也可以不选 Skill，直接通过对话说明要求。</p>
    {status && <p role="status" className="rounded bg-green-50 p-3 text-sm text-green-800">{status}</p>}
    {error && <p role="alert" className="rounded bg-red-50 p-3 text-sm text-red-800">{error}</p>}
    {loading && <p role="status">正在读取 Skills…</p>}
    {!loading && <>
      <section className="space-y-2 rounded-xl bg-white p-4 shadow">
        <h2 className="font-semibold">BOMBO 内置</h2>
        <p className="text-xs text-gray-600">所有人可读；本示例用于展示结构，实际创作流程由你提供的想法决定。</p>
        {builtin.length === 0 && <p className="text-sm">暂无内置 Skill。</p>}
        {builtin.map(skill => <article key={skill.id} className="rounded border p-3">
          <h3 className="font-medium">{skill.name}</h3><p className="text-sm text-gray-700">{skill.description}</p>
          <p className="mt-2 whitespace-pre-wrap text-sm">{skill.instruction}</p>
          <span className="text-xs text-gray-500">只读 · V{skill.version}</span>
        </article>)}
      </section>
      <section className="space-y-2 rounded-xl bg-white p-4 shadow">
        <h2 className="font-semibold">我的私人 Skills</h2>
        <p className="text-xs text-gray-600">只有当前 BOMBO 账号可见。归档后新创作不可选，已保存文案仍保留创建时的 Skill 快照。</p>
        {personal.length === 0 && <p className="text-sm text-gray-600">你还没有添加私人 Skill。</p>}
        {personal.map(skill => <article key={skill.id} className="space-y-2 rounded border p-3">
          <div><h3 className="font-medium">{skill.name}</h3><p className="text-sm text-gray-700">{skill.description}</p></div>
          <p className="whitespace-pre-wrap text-sm">{skill.instruction}</p>
          <p className="text-xs text-gray-500">V{skill.version} · 仅你可见</p>
          <button type="button" aria-label={`编辑 ${skill.name}`} className="mr-2 rounded border px-3 py-1 text-sm" onClick={() => edit(skill)}>编辑</button>
          <button type="button" aria-label={`归档 ${skill.name}`} className="rounded border px-3 py-1 text-sm" onClick={() => { setError(""); setArchiveTarget(skill); }}>归档</button>
        </article>)}
        <button type="button" className="rounded bg-violet-700 px-3 py-2 text-sm text-white" onClick={() => edit()}>添加写作 Skill</button>
      </section>
    </>}
    {form && <section className="rounded-xl border border-violet-300 bg-white p-4 shadow">
      <h2 className="mb-3 font-semibold">{form.id ? "编辑私人 Skill" : "添加私人 Skill"}</h2>
      <form className="space-y-3" onSubmit={event => void save(event)}>
        <label className="block text-sm">Skill 名称<input aria-label="Skill 名称" required minLength={1} maxLength={80} className={input} value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label>
        <label className="block text-sm">Skill 说明<input aria-label="Skill 说明" maxLength={240} className={input} value={form.description} onChange={event => setForm({ ...form, description: event.target.value })} /></label>
        <label className="block text-sm">写作指令<textarea aria-label="写作指令" required minLength={1} maxLength={8000} rows={7} className={input} value={form.instruction} onChange={event => setForm({ ...form, instruction: event.target.value })} /></label>
        <p className="text-xs text-gray-600">写明开头钩子、故事结构、语气、专业知识如何融入和结尾。Skill 是文本规则，不会获得工具或代码权限。</p>
        <button disabled={busy} className="rounded bg-violet-700 px-4 py-2 text-white disabled:opacity-50">保存 Skill</button>
        <button type="button" disabled={busy} className="ml-2 rounded border px-4 py-2" onClick={() => setForm(null)}>取消</button>
      </form>
    </section>}
    {archiveTarget && <section role="dialog" aria-modal="true" aria-label="确认归档 Skill" className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-5">
      <div className="w-full max-w-sm space-y-3 rounded-xl bg-white p-5 shadow-xl">
        <h2 className="font-semibold">确认归档“{archiveTarget.name}”？</h2>
        <p className="text-sm">归档后它不会出现在新文案的 Skill 选择列表中，已有文案快照保留。</p>
        <button type="button" disabled={busy} className="rounded bg-violet-700 px-4 py-2 text-white" onClick={() => void archive()}>确认归档</button>
        <button type="button" disabled={busy} className="ml-2 rounded border px-4 py-2" onClick={() => setArchiveTarget(null)}>取消</button>
      </div>
    </section>}
  </main>;
}
