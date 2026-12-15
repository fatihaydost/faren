import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeleteSourceControl } from "./DeleteSourceControl";

afterEach(cleanup);

describe("DeleteSourceControl", () => {
  it("asks for an in-page confirmation before deleting", async () => {
    const onDelete = vi.fn().mockResolvedValue(true);
    render(<DeleteSourceControl sourceId="src_1" sourceName="Burs Panosu" onDelete={onDelete} />);

    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    expect(onDelete).not.toHaveBeenCalled();
    expect(screen.getByText(/“Burs Panosu” ve tüm kayıtları/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Vazgeç" }));
    expect(screen.getByRole("button", { name: "Kaynağı sil" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    fireEvent.click(screen.getByRole("button", { name: "Kalıcı olarak sil" }));
    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("src_1"));
  });

  it("shows an error when the delete is refused", async () => {
    const onDelete = vi.fn().mockResolvedValue(false);
    render(<DeleteSourceControl sourceId="src_1" sourceName="HN" onDelete={onDelete} />);
    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    fireEvent.click(screen.getByRole("button", { name: "Kalıcı olarak sil" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Kaynak silinemedi");
  });
});
