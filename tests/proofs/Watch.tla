------------------------------- MODULE Watch -------------------------------
(* Two assistants, the runner they start on the watch, and a link that may deliver a file late, again or never.
   TLC tries every order of these steps for a few commands and sessions. With Old = TRUE the steps are those of
   0.3.1, and TLC shows how they went wrong. *)
EXTENDS Naturals, Sequences, FiniteSets
CONSTANTS Users, Commands, Sessions, Old

VARIABLES
  lock,      (* who may operate the watch: a user, or 0 *)
  session,   (* session.json: the number of the session, and what 0.3.1 noted in it *)
  running,   (* sessions whose process is alive *)
  built,     (* sessions whose build has finished *)
  up,        (* sessions whose runner has said that it is ready; this is the log *)
  reading,   (* per user: the session that a status check has read, or 0 *)
  waiting,   (* per user: the command it waits for, or 0 *)
  sent,      (* <<session, command>> handed to devicectl at some time; such a file can arrive at any later moment *)
  files,     (* what has arrived *)
  ran,       (* what the runner has carried out, in order *)
  answered,  (* commands whose answer reached the caller *)
  started, given
vars == <<lock, session, running, built, up, reading, waiting, sent, files, ran, answered, started, given>>

None == [id |-> 0, building |-> FALSE, ready |-> FALSE]
Init == /\ lock = 0 /\ session = None /\ running = {} /\ built = {} /\ up = {} /\ sent = {} /\ files = {} /\ ran = <<>>
        /\ reading = [u \in Users |-> 0] /\ waiting = [u \in Users |-> 0] /\ answered = {} /\ started = 0 /\ given = 0

Lock(u) == lock = 0 /\ lock' = u /\ UNCHANGED <<session, running, built, up, reading, waiting, sent, files, ran, answered, started, given>>
Unlock(u) == lock = u /\ waiting[u] = 0 /\ (running # {} => session.id # 0) /\ lock' = 0 /\ UNCHANGED <<session, running, built, up, reading, waiting, sent, files, ran, answered, started, given>>

(* The process exists before session.json names it. *)
Launch(u) == /\ lock = u /\ waiting[u] = 0 /\ session.id = 0 /\ started < Cardinality(Sessions) /\ running = {}
             /\ started' = started + 1 /\ running' = {started + 1}
             /\ UNCHANGED <<lock, session, built, up, reading, waiting, sent, files, ran, answered, given>>
Note(u) == /\ lock = u /\ session.id = 0 /\ running # {}
           /\ session' = [id |-> started, building |-> TRUE, ready |-> FALSE]
           /\ UNCHANGED <<lock, running, built, up, reading, waiting, sent, files, ran, answered, started, given>>
(* 0.3.1: the build itself noted that it had finished, in the file that Note may be about to write. Now it says so in the log. *)
Built(s) == /\ s \in running \ built /\ built' = built \cup {s}
            /\ session' = IF Old THEN [session EXCEPT !.building = FALSE] ELSE session
            /\ UNCHANGED <<lock, running, up, reading, waiting, sent, files, ran, answered, started, given>>
SayReady(s) == /\ s \in running \cap built /\ up' = up \cup {s}
               /\ UNCHANGED <<lock, session, running, built, reading, waiting, sent, files, ran, answered, started, given>>
Stop(u) == /\ (lock = u \/ Old) /\ waiting[u] = 0 /\ session.id # 0
           /\ running' = running \ {session.id} /\ session' = None
           /\ UNCHANGED <<lock, built, up, reading, waiting, sent, files, ran, answered, started, given>>
Crash(s) == s \in running /\ s = session.id /\ running' = running \ {s} /\ UNCHANGED <<lock, session, built, up, reading, waiting, sent, files, ran, answered, started, given>>

(* A status check needs no lock. It reads session.json, then the log. 0.3.1 wrote the result back into session.json. *)
Read(u) == /\ reading[u] = 0 /\ session.id # 0 /\ reading' = [reading EXCEPT ![u] = session.id]
           /\ UNCHANGED <<lock, session, running, built, up, waiting, sent, files, ran, answered, started, given>>
Conclude(u) == /\ reading[u] # 0 /\ reading' = [reading EXCEPT ![u] = 0]
               /\ session' = IF Old /\ reading[u] \in up /\ ~session.building /\ session.id # 0 THEN [session EXCEPT !.ready = TRUE] ELSE session
               /\ UNCHANGED <<lock, running, built, up, waiting, sent, files, ran, answered, started, given>>
Ready == IF Old THEN session.ready ELSE session.id \in up

Send(u) == /\ lock = u /\ waiting[u] = 0 /\ Ready /\ session.id \in running /\ given < Cardinality(Commands)
           /\ given' = given + 1 /\ waiting' = [waiting EXCEPT ![u] = given + 1] /\ sent' = sent \cup {<<session.id, given + 1>>}
           /\ UNCHANGED <<lock, session, running, built, up, reading, files, ran, answered, started>>
Arrive == \E f \in sent \ files : files' = files \cup {f} /\ UNCHANGED <<lock, session, running, built, up, reading, waiting, sent, ran, answered, started, given>>
Ran == {ran[i] : i \in DOMAIN ran}
(* 0.3.1 took any file it had not carried out yet, from one folder for all sessions; now only one later than the last, from its own. *)
Carry(s) == \E f \in files :
              /\ s \in running /\ s \in up /\ (f[1] = s \/ Old)
              /\ IF Old THEN f \notin Ran ELSE \A g \in Ran : g[1] = s => g[2] < f[2]
              /\ ran' = Append(ran, f)
              /\ UNCHANGED <<lock, session, running, built, up, reading, waiting, sent, files, answered, started, given>>
Answer(u) == \E f \in Ran : /\ waiting[u] = f[2] /\ waiting' = [waiting EXCEPT ![u] = 0] /\ answered' = answered \cup {f[2]}
                            /\ UNCHANGED <<lock, session, running, built, up, reading, sent, files, ran, started, given>>
GiveUp(u) == waiting[u] # 0 /\ waiting' = [waiting EXCEPT ![u] = 0] /\ UNCHANGED <<lock, session, running, built, up, reading, sent, files, ran, answered, started, given>>

Next == \/ \E u \in Users : Lock(u) \/ Unlock(u) \/ Launch(u) \/ Note(u) \/ Stop(u) \/ Read(u) \/ Conclude(u) \/ Send(u) \/ Answer(u) \/ GiveUp(u)
        \/ \E s \in Sessions : Built(s) \/ SayReady(s) \/ Crash(s) \/ Carry(s)
        \/ Arrive
Spec == Init /\ [][Next]_vars

(* A tap happens at most once, however often its file is delivered. *)
AtMostOnce == \A i, j \in DOMAIN ran : i # j => ran[i] # ran[j]
(* What the caller was told is uncertain has happened before the next command, or never will. *)
InOrder == \A i, j \in DOMAIN ran : i < j => ran[i][2] < ran[j][2]
(* A command goes to a runner that has said it is ready, and is carried out by that one only. *)
ReadyIsTrue == Ready /\ session.id # 0 => session.id \in up
(* A finished build is noticed. Otherwise the start would never end. *)
BuildIsNoticed == session.id \in built => ~(IF Old THEN session.building ELSE session.id \notin built)
OneAtATime == \A u, v \in Users : waiting[u] # 0 /\ waiting[v] # 0 => u = v
AnswerIsReal == \A c \in answered : \E i \in DOMAIN ran : ran[i][2] = c
============================================================================
