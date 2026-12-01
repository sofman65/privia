import { FileText } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card"
import type { ChatSourcesProps, Source } from "@/types/chat"

function locator(source: Source): string | null {
  const parts = [source.section, source.page != null ? `p. ${source.page}` : null].filter(Boolean)
  return parts.length ? parts.join(" · ") : null
}

export function ChatSources({ sources }: ChatSourcesProps) {
  if (!sources || sources.length === 0) return null

  return (
    <div className="flex flex-wrap gap-2" aria-label="Sources">
      {sources.map((source, i) => {
        const where = locator(source)
        return (
          <HoverCard key={source.chunk_id ?? `${source.document_id}-${i}`} openDelay={150}>
            <HoverCardTrigger asChild>
              <Badge
                variant="secondary"
                className="max-w-[16rem] cursor-default gap-1.5 text-xs font-normal"
                tabIndex={0}
              >
                <span className="font-semibold tabular-nums">[{i + 1}]</span>
                <FileText className="h-3 w-3 shrink-0" />
                <span className="truncate">{source.title}</span>
                {where && <span className="shrink-0 text-muted-foreground">{where}</span>}
              </Badge>
            </HoverCardTrigger>
            <HoverCardContent className="w-80 space-y-2 text-sm" align="start">
              <div className="font-medium leading-snug">{source.title}</div>
              {where && <div className="text-xs text-muted-foreground">{where}</div>}
              {source.snippet && (
                <blockquote className="border-l-2 pl-3 text-xs leading-relaxed text-muted-foreground">
                  {source.snippet}
                </blockquote>
              )}
              {source.url && (
                <a
                  href={source.url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-xs underline underline-offset-2"
                >
                  Open document
                </a>
              )}
            </HoverCardContent>
          </HoverCard>
        )
      })}
    </div>
  )
}
