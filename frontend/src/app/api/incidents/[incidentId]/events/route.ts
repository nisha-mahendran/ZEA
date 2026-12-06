import { NextResponse } from "next/server";

type RouteContext = { params: Promise<{ incidentId: string }> };

export async function GET(_request: Request, { params }: RouteContext) {
  const { incidentId } = await params;
  const baseUrl = (process.env.ZEA_API_URL || "http://127.0.0.1:8000").replace(
    /\/+$/,
    "",
  );

  try {
    const response = await fetch(
      `${baseUrl}/incidents/${encodeURIComponent(incidentId)}/events`,
      { cache: "no-store" },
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
