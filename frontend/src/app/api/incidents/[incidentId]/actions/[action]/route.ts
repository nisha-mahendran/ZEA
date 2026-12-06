import { NextResponse } from "next/server";

type RouteContext = {
  params: Promise<{ incidentId: string; action: string }>;
};

export async function POST(_request: Request, { params }: RouteContext) {
  const { incidentId, action } = await params;
  if (
    action !== "investigate" &&
    action !== "reinvestigate" &&
    action !== "verify" &&
    action !== "apply" &&
    action !== "redeploy"
  ) {
    return NextResponse.json({ detail: "Unknown incident action" }, { status: 404 });
  }

  const baseUrl = (process.env.ZEA_API_URL || "http://127.0.0.1:8000").replace(
    /\/+$/,
    "",
  );
  try {
    const response = await fetch(
      `${baseUrl}/incidents/${encodeURIComponent(incidentId)}/actions/${action}`,
      { method: "POST", cache: "no-store" },
    );
    return new NextResponse(await response.text(), {
      status: response.status,
      headers: {
        "content-type":
          response.headers.get("content-type") || "application/json",
      },
    });
  } catch {
    return NextResponse.json(
      { detail: "Could not reach the ZEA API. Check the backend and try again." },
      { status: 502 },
    );
  }
}
