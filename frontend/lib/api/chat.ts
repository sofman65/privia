import { env } from "@/lib/env"
import { getToken } from "@/lib/auth"
import type { Source } from "@/types/chat"
import { apiFetch } from "./client"

export const chatUrls = {
  stream: () => `${env.apiUrl}/api/stream`,
  ws: () => `${env.wsUrl}/api/ws/chat`,
}

export const queryChat = (question: string, conversationId?: string) => {
  const token = getToken()
  const headers: Record<string, string> = {}
  if (token) headers["Authorization"] = `Bearer ${token}`

  const payload: { question: string; conversation_id?: string } = { question }
  if (conversationId) payload.conversation_id = conversationId

  return apiFetch<{
    answer: string
    sources?: Source[]
    mode?: string
    confidence?: number
    conversation_id?: string
  }>(
    "/api/query",
    {
      method: "POST",
      body: JSON.stringify(payload),
      headers,
    }
  )
}
