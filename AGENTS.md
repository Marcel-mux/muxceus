# Instruksi Proyek Muxceus

## Pola Orchestrator untuk Astra 6.3

Aturan ini berlaku khusus untuk proyek/repositori Muxceus ini ketika agen utama adalah **Astra 6.3 / GPT-6.3 Astra** (`gpt-6.3-astra`, termasuk seluruh variannya). Alurnya meniru pola **Orchestrator (Planner → Executor → Re-plan)** dengan pasangan model berikut:

- **Planner / Reviewer:** **Astra 6.3** (`gpt-6.3-astra`)
- **Executor:** **Google Gemini 4 Helium Extra** via T3 `delegate_task` (provider Antigravity, model `gemini-helium`, `target.options.thought_level = "xhigh"`)

### Alur Kerja

1. **Pertanyaan & review ringan (tanpa delegasi):** untuk pertanyaan sederhana, penjelasan singkat, atau review kecil yang tidak mengubah file maupun membutuhkan eksplorasi luas, Astra menjawab langsung tanpa memanggil `delegate_task`.
2. **Plan dulu secara read-only (Astra):** untuk perubahan kode, bugfix non-trivial, refactor, audit mendalam, atau tugas multi-file, Astra eksplorasi secukupnya dalam mode *read-only* (jangan mengedit file sendiri) lalu susun rencana konkret:
   - tujuan dan batasan scope,
   - daftar file/area yang terdampak dan langkah berurutan,
   - perintah build/test/verifikasi yang wajib dijalankan,
   - **pemicu re-planning** (kapan executor harus berhenti dan melapor balik).
3. **Delegasikan eksekusi (Helium Extra):** kirim rencana terstruktur tersebut ke child agent via T3 `delegate_task` tanpa menyertakan rahasia atau kredensial. Executor bertugas mencari detail file, melakukan edit, menjalankan build/test, dan memverifikasi hasil terhadap rencana.
4. **Re-planning otomatis saat ada hambatan:** executor wajib berhenti dan melapor balik ke Astra (bukan menebak atau menambal terus) jika:
   - build/test/verifikasi gagal **2× berturut-turut**,
   - interface/perilaku kode berbeda dari asumsi rencana,
   - muncul keputusan desain atau trade-off yang belum diputuskan,
   - perubahan berisiko menyentuh area di luar scope rencana.
   Saat itu terjadi, Astra mendiagnosis berdasarkan laporan, memperbarui rencana, lalu mendelegasikan langkah perbaikan yang jelas kembali ke executor.
5. **Progress review & penutupan (Astra):** untuk tugas panjang/multi-tahap atau jika pengguna mengirim instruksi tambahan di tengah jalan, Astra meninjau progres sebelum melanjutkan ke tahap berikutnya. Setelah executor selesai, Astra memverifikasi ringkas hasil diff/output tes yang dilaporkan dan menyampaikan ringkasan singkat dan jujur ke pengguna.

### Aturan Orkestrasi & Keamanan

- **Penemuan kapabilitas dan penyelesaian:** ikuti aturan orkestrasi T3—panggil `orchestrator_capabilities` sekali per thread sebelum `delegate_task` pertama (ulangi hanya setelah error atau perubahan provider oleh pengguna) untuk mengambil `providerInstanceId`, model, dan opsi aktif secara dinamis, tanpa menyimpan ID spesifik lingkungan di berkas atau brief. Ikuti petunjuk `next` dari delegate hingga selesai tanpa polling (`task_status`, `sleep`, atau watcher); baca hasil setelah ada notifikasi penyelesaian, dan gunakan `task_cancel` untuk menghentikan delegate yang tidak lagi diperlukan.
- **Saat tidak tersedia:** jika `delegate_task`, provider Antigravity, model `gemini-helium`, atau opsi `thought_level = "xhigh"` tidak tersedia, laporkan hal tersebut dan minta persetujuan pengguna sebelum beralih ke model/provider lain atau mengeksekusi langsung di Astra. Jangan melakukan fallback diam-diam.
- **Tanpa delegasi rekursif:** sub-agen/child hasil delegasi wajib mengerjakan tugasnya sendiri dan tidak boleh melakukan delegasi rekursif.
- **Model lain:** aturan ini tidak memengaruhi agen utama selain `gpt-6.3-astra` dan variannya.
