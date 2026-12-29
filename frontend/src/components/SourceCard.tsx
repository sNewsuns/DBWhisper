import { BookMarked, FileText } from 'lucide-react'
import type { Source } from '../types'

export default function SourceCard({ source, index }: { source: Source; index: number }) {
  const metadata = source.metadata || {}
  const title = String(metadata.title || metadata.filename || metadata.source || `知识片段 ${index + 1}`)
  const location = metadata.page ? `第 ${String(metadata.page)} 页` : metadata.chunk_index !== undefined ? `片段 ${Number(metadata.chunk_index) + 1}` : '知识库'
  return (
    <article className="source-card">
      <div className="source-top"><span className="source-index">{index + 1}</span><FileText size={15} /><strong title={title}>{title}</strong>{source.score != null && <span className="source-score">{Math.round(source.score * 100)}%</span>}</div>
      <p>{source.snippet || source.content}</p>
      <div className="source-foot"><BookMarked size={12} />{location}</div>
    </article>
  )
}
