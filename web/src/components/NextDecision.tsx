import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type PendingItem } from "../api";
import { threadPath, waitingLabel } from "../vocab";

/** After a decision on a feature's own page: the next one waiting on you, so you can keep going
 * without going back to the list. (In Decisions, the list already moves to the next one.) */
export function NextDecision({ after }: { after: string }) {
  const [next, setNext] = useState<PendingItem | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    api
      .inbox(true)
      .then((items) => {
        if (live) setNext(items.find((i) => i.can_decide && i.feature_id && i.feature_id !== after) ?? null);
      })
      .catch(() => live && setNext(null));
    return () => {
      live = false;
    };
  }, [after]);

  if (next === undefined) return null;
  return (
    <p className="note next-decision" role="status">
      Decision recorded.{" "}
      {next ? (
        <>
          Next waiting on you:{" "}
          <Link to={threadPath(next.feature_id!)}>
            {next.title ?? next.feature_id} ({waitingLabel(next, next.product_id)})
          </Link>{" "}
          · <Link to="/inbox">All decisions</Link>
        </>
      ) : (
        <>
          Nothing else is waiting on you. <Link to="/inbox">Decisions</Link>
        </>
      )}
    </p>
  );
}
