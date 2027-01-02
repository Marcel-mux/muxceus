/** Crosshair lockup. Keep the lettering as outlines so small headers match the original artwork. */
export function Brand({ markOnly = false }: { markOnly?: boolean }) {
  return (
    <svg className="brand" role="img" aria-label="Muxceus" viewBox={markOnly ? "0 0 191 178" : "0 0 1210 178"} fill="currentColor">
      <g fill="var(--accent)">
        <Crosshair />
      </g>
      {!markOnly && <Lettering />}
    </svg>
  );
}

// Shared outlines keep the wordmark and Ceus aligned at any size.
export function Crosshair() {
  return (
    <>
      <path className="mark-left" d="M51 0 87 36 67 57 51 41 30 62V116L51 137 67 121 87 142 51 178 0 130V48Z" />
      <path className="mark-right" d="M140 0 104 36 124 57 140 41 161 62V116L140 137 124 121 104 142 140 178 191 130V48Z" />
      <path className="mark-core" fillRule="evenodd" d="M95.5 51 133.5 89 95.5 127 57.5 89ZM95.5 75 81.5 89 95.5 103 109.5 89Z" />
    </>
  );
}

function Lettering() {
  return (
    <g>
      <path d="M256 159V19H281L326 70 370 19H395V159H368V59L326 108 283 59V159Z" />
      <path d="M416 19H443V121L456 133H492L505 121V19H532V133L507 159H442L416 133Z" />
      <path fill="var(--accent)" d="M553 19H586L615 64 643 19H677L631 88 677 159H643L615 113 586 159H553L599 88Z" />
      <path d="M722 19H810L788 45H735L724 56V122L735 133H788L810 159H722L697 133V45Z" />
      <path d="M830 19H940L918 45H857V75H921V100H857V133H940V159H830Z" />
      <path d="M961 19H988V121L1001 133H1037L1050 121V19H1077V133L1052 159H987L961 133Z" />
      <path d="M1123 19H1210L1188 45H1134L1124 55V70L1134 78H1185L1210 103V133L1185 159H1097L1119 133H1172L1183 124V108L1174 103H1123L1097 78V45Z" />
    </g>
  );
}
