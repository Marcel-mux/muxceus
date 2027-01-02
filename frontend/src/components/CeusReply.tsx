import { memo, type ReactNode } from "react";

// Keep logs inert. Only a small subset of formatting becomes React elements.
// Never interpret HTML, links, or embedded images returned by the model.
function inline(line: string) {
  return line.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g).map((text, i) => {
    if (i % 2 === 0) return text;
    return text[0] === "`" ? <code key={i}>{text.slice(1, -1)}</code> :
      <strong key={i}>{text.slice(2, -2)}</strong>;
  });
}

export const CeusReply = memo(function CeusReply({ text }: { text: string }) {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  for (let i = 0; i < lines.length;) {
    const start = i;
    const line = lines[i++];
    if (!line.trim()) continue;
    if (line.startsWith("```")) {
      const from = i;
      while (i < lines.length && !lines[i].startsWith("```")) i++;
      blocks.push(<pre key={start}><code>{lines.slice(from, i).join("\n")}</code></pre>);
      i++;
    } else if (/^#{1,6} /.test(line)) {
      blocks.push(<h4 key={start}>{inline(line.slice(line.indexOf(" ") + 1))}</h4>);
    } else if (/^[-*] /.test(line)) {
      const items = [line];
      while (i < lines.length && /^[-*] /.test(lines[i])) items.push(lines[i++]);
      blocks.push(<ul key={start}>{items.map((item, n) => <li key={n}>{inline(item.slice(2))}</li>)}</ul>);
    } else {
      blocks.push(<p key={start}>{inline(line)}</p>);
    }
  }
  return <>{blocks}</>;
});
