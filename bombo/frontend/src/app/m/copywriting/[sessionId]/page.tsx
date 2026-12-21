"use client";

import { useParams } from 'next/navigation';
import { Conversation } from './conversation';

// The Next.js route of the conversation. The conversation itself lives in
// ./conversation: a page file of the App Router may only export the route
// component, so the testable piece of the workbench is a module of its own.
export default function CopywritingChat() {
  const {sessionId} = useParams<{sessionId:string}>();
  return <Conversation key={sessionId} id={sessionId} />;
}
