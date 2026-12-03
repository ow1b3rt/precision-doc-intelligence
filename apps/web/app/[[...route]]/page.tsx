import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { WorkspaceApp } from "../workspace";

export default async function Page({ params }: { params: Promise<{ route?: string[] }> }) {
  const { route = [] } = await params;
  if (route[0] !== "login" && !(await cookies()).has("ndi_session")) redirect("/login");
  return <WorkspaceApp route={route} />;
}
