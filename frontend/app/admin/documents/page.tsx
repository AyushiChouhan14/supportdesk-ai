import { DocumentsManager } from "@/components/admin/documents-manager"

export default function DocumentsPage() {
  return (
    <>
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-2xl font-medium tracking-tight">
          Documents
        </h1>
        <p className="text-muted-foreground">
          Policies and FAQs the assistant uses to answer customers. Each upload
          is split into passages and indexed in the background.
        </p>
      </div>
      <DocumentsManager />
    </>
  )
}
