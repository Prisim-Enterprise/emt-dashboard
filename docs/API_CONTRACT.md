# EMT Central Dashboard: API contract for the field apps

This is the contract between the dashboard's API and the three apps that send it data: the **customer app** (the SOS app),
the **rider (bike) app** and the **ambulance app**. A short reference for the **hospital portal** is at the end, because it
uses the same API.

> **This file is generated.** Every request and response below was produced by calling the real API
> (`backend/tools/gen_api_contract.py` drives one whole case through the public HTTP API on a fresh demo database).
> Do not edit it by hand: change the API or `backend/tools/api_contract.py` and regenerate. A test fails if a route a device
> role may call is missing from the section for that app. All people, phones and clinical values in the examples are demo data.

## 0. Conventions every app follows

* **Base URL:** `https://<dashboard host>/api` for requests and `wss://<dashboard host>/ws` for the live feed. JSON in and out
  (`Content-Type: application/json`). The examples show paths relative to the host (`POST /api/cases`).
* **Authentication:** `Authorization: Bearer <access_token>` on every call except the open ones (`GET /api/health`,
  `POST /api/auth/login`, `POST /api/app/register`). How each app gets its token is in its own section.
* **Times** are UTC ISO-8601 strings with milliseconds, for example `2026-12-11T08:09:08.645+00:00`. The dashboard shows India time.
  Apps send times (only `taken_at` on a vitals reading) in ISO-8601 with an offset.
* **Coordinates** are decimal degrees, WGS84. The API rejects points outside the Bengaluru box (latitude 12.70 to 13.25, longitude 77.30 to 77.90) with `422`.
* **Errors** are `{"detail": "<text for a person>"}`. A `422` carries a list: `{"detail": [{"loc": ["body", "lat"], "msg": "..."}]}`.
* **Who you are** is always taken from your token. No call accepts an actor, a user name or a role from the body. Everything you do is
  written to the case's audit trail under your account.
* **Nothing is retried for you.** Calls that change a case are not idempotent: if a call times out, read the case (`GET /api/cases/{id}`)
  before sending it again.

### Status codes every app must handle

| Code | Meaning in this API |
|---|---|
| `400` | The request is understood but refused by a rule (feedback before the case is closed, a vitals reading with no measurement, a wrong current password). The `detail` says why. Do not retry unchanged. |
| `401` | No token, a bad token, or an expired one. Refresh it (`POST /api/auth/refresh`) while it is still valid; once it has expired, sign in again (customer app: register again). |
| `403` | You are signed in but may not do this: a case that is not yours, a move your role may not make, or (customer app) a blocked install. Any field app also gets `403` with `This app has been disconnected by the control room` after an admin disconnects it (sign-in included); show that message and stop calling until the control room connects it again. Do not retry. |
| `404` | The case, responder or hospital does not exist. |
| `409` | The case's lifecycle does not allow that move from its current status. Read the case and decide again. |
| `422` | The body failed validation (a missing or out-of-range field). Fix the request. |
| `429` | Too many wrong passwords (the account is locked for a few minutes) or too many wrong registration keys (the address waits). Honour the `Retry-After` header (seconds). |

### The case lifecycle

A case only ever moves along these edges (`backend/app/state_machine.py` is the single definition). `CLOSED`, `CLOSED_NO_TRANSPORT`,
`CANCELLED` and `DUPLICATE` are final.

| From | May go to |
|---|---|
| `NEW` | `CANCELLED`, `DUPLICATE`, `TRIAGED` |
| `TRIAGED` | `AMBULANCE_REQUESTED`, `BIKE_ASSIGNED`, `CANCELLED`, `DUPLICATE` |
| `BIKE_ASSIGNED` | `BIKE_EN_ROUTE`, `CANCELLED`, `DUPLICATE`, `TRIAGED` |
| `BIKE_EN_ROUTE` | `BIKE_ON_SCENE`, `CANCELLED`, `DUPLICATE` |
| `BIKE_ON_SCENE` | `AMBULANCE_REQUESTED`, `CLOSED_NO_TRANSPORT` |
| `AMBULANCE_REQUESTED` | `AMBULANCE_ASSIGNED`, `CANCELLED`, `DUPLICATE` |
| `AMBULANCE_ASSIGNED` | `AMBULANCE_EN_ROUTE`, `AMBULANCE_REQUESTED`, `CANCELLED`, `DUPLICATE` |
| `AMBULANCE_EN_ROUTE` | `CANCELLED`, `PATIENT_PICKED_UP` |
| `PATIENT_PICKED_UP` | `AT_HOSPITAL` |
| `AT_HOSPITAL` | `HANDED_OVER` |
| `HANDED_OVER` | `CLOSED` |

The full table is also served by `GET /api/meta` (`transitions`).

### Location updates

Only the rider and ambulance apps send positions: `POST /api/responders/{id}/location`. The dashboard marks a position **stale after 60 seconds**
without an update and ranks stale responders last when it looks for the nearest one, so send **at least every 30 seconds while the app is online**.
Recommended: **every 5 seconds while en route** (to the scene or to the hospital) and **every 15 seconds otherwise** while on shift.
There is no server-side rate limit today. (The 5 s and 15 s figures are my recommendation and are to be confirmed with operations;
the 60 s stale limit is a setting in `backend/app/config.py`.) The customer app sends its position once, inside the SOS, and never again.

### Emergency type (optional, on every SOS)

An SOS may carry `emergency_type`, one of the codes below (anything else is a `422`). It is optional: send it when the person has said what is wrong
(the customer app's picker, or the call-taker's phone dialog on the dashboard). When it is sent, the dashboard sets the case's starting `priority`
from its rule table (the **suggested priority** column shows the shipped defaults, which an admin can change on the Rules page; they are placeholders until operations confirms them),
records that as an `AUTO_PRIORITY` event by `system:priority-rules`, and alerts dispatch at once if it is `CRITICAL`. A dispatcher still confirms or changes it. With no type the case
starts at `NORMAL` and waits for a dispatcher, exactly as before. The type is health information: only the dispatch, operations and doctor roles and the responder on the case ever see it; the customer app never gets it back.
The current list is also served by `GET /api/meta` (`emergency_types`: `code` and `label`).

| `emergency_type` | Label | Suggested priority (default) |
|---|---|---|
| `NOT_BREATHING` | Not breathing | `CRITICAL` |
| `BREATHING_DIFFICULTY` | Breathing difficulty | `HIGH` |
| `UNCONSCIOUS` | Unconscious | `CRITICAL` |
| `CHEST_PAIN` | Chest pain | `CRITICAL` |
| `SEVERE_BLEEDING` | Severe bleeding | `CRITICAL` |
| `ROAD_ACCIDENT` | Road accident | `HIGH` |
| `STROKE_SIGNS` | Stroke signs | `CRITICAL` |
| `SEIZURE` | Seizure | `HIGH` |
| `BURNS` | Burns | `HIGH` |
| `PREGNANCY` | Pregnancy / childbirth | `HIGH` |
| `FALL_INJURY` | Fall / injury | `NORMAL` |
| `OTHER` | Other | `NORMAL` |

---

## 1. Customer app (role `USER_APP`)

### 1.1 Signing in and refreshing the token

There is **no username or password**. Each install registers once with a **registration key** that the dashboard admin sets
(Admin > App installs). The key is shared by the app builds, so keep it in the app's configuration, not in the open.

#### `POST /api/app/register`

Register this install. Returns the install's own device token, valid for about 180 days. Store it securely (keychain or keystore) and use it for everything else. Call this once per install, not on every start. Errors: `403` for a wrong key or when registration is closed, `429` after too many wrong keys from one address.

**Request**
```http
POST /api/app/register
Content-Type: application/json

{
  "registration_key": "demo-registration-key"
}
```
**Response** `201`
```json
{
  "install_id": 52,
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_at": "2027-06-20T11:28:59.440+00:00"
}
```


#### `POST /api/auth/refresh`

Swap a still-valid token for a fresh one. Call it when `expires_at` is within a few days. If the token has already expired the call fails with `401` and the app must register again (a new install: its earlier cases are no longer listed for it, but the dashboard still has them).

**Request**
```http
POST /api/auth/refresh
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_at": "2027-06-20T11:28:59.489+00:00"
}
```


An admin can **block** an install. From then on every call from it, including `refresh` and the live feed, is refused with `403` and the detail
`This app install has been blocked`; show the customer a message to call the emergency number instead.

### 1.2 Order of calls through a case

1. `POST /api/app/register` once, at first launch. Keep the token.
2. `POST /api/cases` when the customer presses SOS. Send the position (and an optional description, emergency type, caller name and phone). The response is the customer view of the new case: keep its `id` and `code`.
3. Open the live feed `wss://.../ws?token=<token>` and show each `case` message: `NEW` → `TRIAGED` (priority set) → `BIKE_ASSIGNED` (a bike `code` and `eta_min` appear) → `BIKE_EN_ROUTE` → `BIKE_ON_SCENE` → `AMBULANCE_ASSIGNED` (ambulance `code` and `eta_min`) → `AMBULANCE_EN_ROUTE` → `PATIENT_PICKED_UP` → `AT_HOSPITAL` → `HANDED_OVER` → `CLOSED`.
   If the feed drops, call `GET /api/cases/{id}` for the current state, then reconnect.
4. While the case is open the customer may add what they know: `POST /api/cases/{id}/patient` (name, age, conditions, allergies, any field optional).
5. A second SOS while one is open does **not** create a second case: it is added to the open one (`200`, `"attached": true`, with a `message` to show). Do not retry it as a new emergency.
6. After `CLOSED` (or `CLOSED_NO_TRANSPORT`) the app may send `POST /api/cases/{id}/feedback` (a rating 1 to 5 and a comment).

### 1.3 Endpoints the customer app may call

#### `POST /api/auth/logout`

Sign out on the server: the token this is sent with stops working at once (`401` on its next use), on every server instance. The app then forgets the token as before (customer app: registers again as a fresh install). Answers `{"ok": true, "revoked": true}`; `revoked` is `false` for a token issued before tokens could be ended one by one, which simply runs out at its expiry.

**Request**
```http
POST /api/auth/logout
Authorization: Bearer <token>
```

#### `POST /api/cases`

Raise an SOS. `source` must be `APP` and `priority` must be left out (the rules or the dispatcher set it). Only `lat` and `lng` are required. `emergency_type` is optional (see section 0: it sets the case's starting priority). `patient` may carry the patient details (same fields as the patient endpoint). `injured_regions` is optional: the body areas the caller picked as hurt, at most 12, from `HEAD`, `FACE`, `NECK`, `CHEST_R`, `CHEST_L`, `ABDOMEN_UPPER`, `ABDOMEN_LOWER`, `PELVIS`, `UPPER_BACK`, `LOWER_BACK` and, each with `_R` or `_L` for the patient's own right or left, `SHOULDER`, `UPPER_ARM`, `FOREARM`, `HAND`, `THIGH`, `KNEE`, `LOWER_LEG`, `FOOT` (for example `LOWER_LEG_L`). The control room sees them on the patient's body figure as reported by the caller; an unknown name is `422`. They are ignored when the SOS joins an open one. The response contains only what the customer screen needs. If the install already has an open SOS the response is `200` with `attached: true` instead of `201`: see 1.2 step 5. Sending more than the allowed number of SOS in an hour never refuses an SOS; the dashboard flags it for a dispatcher and the response looks the same.

**Request**
```http
POST /api/cases
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": 12.926,
  "lng": 77.585,
  "description": "Elderly man collapsed, struggling to breathe",
  "source": "APP",
  "emergency_type": "BREATHING_DIFFICULTY",
  "caller_name": "Test Caller",
  "caller_phone": "9000000000"
}
```
**Response** `201`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "NEW",
  "priority": "HIGH",
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "bike": null,
  "ambulance": null,
  "attached": false
}
```

**Request**
```http
POST /api/cases
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": 12.926,
  "lng": 77.585,
  "description": "He is breathing but very pale",
  "source": "APP"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "NEW",
  "priority": "HIGH",
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "bike": null,
  "ambulance": null,
  "attached": true,
  "message": "You already have an open emergency. Your message was added to it."
}
```


#### `GET /api/cases`

The cases this install created, newest first, in the customer view. `?scope=all` includes finished ones; the default is open cases only.

**Request**
```http
GET /api/cases
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 1,
    "code": "EMT-261222-0001",
    "status": "BIKE_ON_SCENE",
    "priority": "HIGH",
    "created_at": "2026-12-22T11:28:59.593+00:00",
    "bike": {
      "code": "B-JAY-2",
      "eta_min": null,
      "crew_name": "Demo crew B-JAY-2",
      "contact_phone": "080-0000-0000",
      "registration_no": null,
      "lat": null,
      "lng": null
    },
    "ambulance": null
  }
]
```


#### `GET /api/announcements`

The current announcements the admin sent to the customer app, newest first. The same announcements also arrive in the inbox (`GET /api/app/v1/notifications`, type `general`), so an app that shows the inbox needs nothing more.

**Request**
```http
GET /api/announcements
Authorization: Bearer <token>
```
**Response** `200`
```json
[]
```


#### `GET /api/cases/{case_id}`

One case this install created, in the customer view. A case someone else created is `403`.

**Request**
```http
GET /api/cases/1
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_ON_SCENE",
  "priority": "HIGH",
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "bike": {
    "code": "B-JAY-2",
    "eta_min": null,
    "crew_name": "Demo crew B-JAY-2",
    "contact_phone": "080-0000-0000",
    "registration_no": null,
    "lat": null,
    "lng": null
  },
  "ambulance": null
}
```


#### `POST /api/cases/{case_id}/patient`

Add or change patient details on a case this install created, while it is open. Only the fields sent change. The reply is `{"ok": true}`: the app never gets the case record back.

**Request**
```http
POST /api/cases/1/patient
Authorization: Bearer <token>
Content-Type: application/json

{
  "allergies": "Demo: penicillin"
}
```
**Response** `200`
```json
{
  "ok": true
}
```


#### `POST /api/cases/{case_id}/feedback`

Rate a case this install created, after it is closed. `rating` 1 to 5, optional `comment` (up to 1000 characters). Before closure: `400`.

**Request**
```http
POST /api/cases/1/feedback
Authorization: Bearer <token>
Content-Type: application/json

{
  "rating": 5,
  "comment": "Fast and kind. Thank you."
}
```
**Response** `200`
```json
{
  "ok": true,
  "rating": 5,
  "feedback_at": "2026-12-22T11:29:01.886+00:00"
}
```


#### `POST /api/cases/{case_id}/caller-cancel`

The caller cancels their own SOS. Optional JSON body `{"reason": "...", "note": "..."}` (each up to 200 characters), shown to the dispatcher; an empty body or `{}` still works. `reason` is a code the app offers (`noLongerNeeded`, `sentByMistake`, `goingMyself`, `helpFromOthers`, `takingTooLong`, `other`), shown as its label ("Sent by mistake"); any other text is shown as it is. `note` is the caller's own words (the app asks for them with `other`) and follows the label: "Other reason: Found a taxi". Allowed until a responder has reached the patient; after that, or once the case is over, `409` with a `detail` to show. The reply is the customer view with `status: CANCELLED`. The dispatcher sees the cancellation at once, marked as done by the caller, and the request stays on the dispatch board under "Cancelled by caller".


#### `POST /api/cases/{case_id}/caller-location`

The caller's live position while they wait: `lat`, `lng` (inside Bengaluru) and optional `accuracy` in metres. Send it every 10 s or so after a move. Once a responder is on scene, or the case is over, the reply is `{"ok": true, "ignored": true}`: stop sending. The dispatcher's map shows it as the caller's position, separate from the SOS location.


#### `POST /api/cases/{case_id}/photos`

A photo of the scene or injury: multipart field `photo`, JPG or PNG (checked by content), 5 MB, at most 3 per case (`409` after that), only while the case is open. Reply `201` with `photo_count`. The app can never read photos back; only staff with clinical view and the hospital on the case can, never a bike or an ambulance (`GET /api/cases/{case_id}/photos/{photo_id}`).


#### `GET /api/me`

Who this token is: the install's account, its role and its permissions. Useful to check a stored token still works.

**Request**
```http
GET /api/me
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 52,
  "username": "install-999cd5f3",
  "display_name": "App install",
  "role": "USER_APP",
  "responder_id": null,
  "hospital_id": null,
  "actor": "user-app:install-999cd5f3",
  "must_change_password": false,
  "permissions": [
    "announcements.read",
    "cases.caller",
    "... 5 more"
  ]
}
```


#### `POST /api/me/password`

Not used by installs (they have no password). It exists on the API for every account type.


#### `GET /api/meta`

The status and priority names and the lifecycle table (section 0), so the app need not hard-code them.

**Request**
```http
GET /api/meta
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "statuses": [
    "NEW",
    "TRIAGED",
    "... 13 more"
  ],
  "priorities": [
    "CRITICAL",
    "HIGH",
    "... 1 more"
  ],
  "emergency_types": [
    {
      "code": "NOT_BREATHING",
      "label": "Not breathing"
    },
    {
      "code": "BREATHING_DIFFICULTY",
      "label": "Breathing difficulty"
    },
    "... 10 more"
  ],
  "transitions": {
    "NEW": [
      "CANCELLED",
      "DUPLICATE",
      "... 1 more"
    ],
    "TRIAGED": [
      "AMBULANCE_REQUESTED",
      "BIKE_ASSIGNED",
      "... 2 more"
    ],
    "BIKE_ASSIGNED": [
      "BIKE_EN_ROUTE",
      "CANCELLED",
      "... 2 more"
    ],
    "BIKE_EN_ROUTE": [
      "BIKE_ON_SCENE",
      "CANCELLED",
      "... 1 more"
    ],
    "BIKE_ON_SCENE": [
      "AMBULANCE_REQUESTED",
      "CLOSED_NO_TRANSPORT"
    ],
    "AMBULANCE_REQUESTED": [
      "AMBULANCE_ASSIGNED",
      "CANCELLED",
      "... 1 more"
    ],
    "AMBULANCE_ASSIGNED": [
      "AMBULANCE_EN_ROUTE",
      "AMBULANCE_REQUESTED",
      "... 2 more"
    ],
    "AMBULANCE_EN_ROUTE": [
      "CANCELLED",
      "PATIENT_PICKED_UP"
    ],
    "PATIENT_PICKED_UP": [
      "AT_HOSPITAL"
    ],
    "AT_HOSPITAL": [
      "HANDED_OVER"
    ],
    "HANDED_OVER": [
      "CLOSED"
    ]
  },
  "control_room_phone": null
}
```


#### `GET /api/health`

Open. `{"ok": true}` when the API is up. No token needed.

**Request**
```http
GET /api/health
```
**Response** `200`
```json
{
  "ok": true
}
```


### 1.4 Errors the customer app must handle

| Code | When you get it | What to do |
|---|---|---|
| `400` | Feedback before the case is closed; other rule violations. | Show the `detail`; do not retry unchanged. |
| `401` | Missing, bad or expired token. | Refresh while valid; otherwise register again. |
| `403` | A case that is not this install's; or the install has been blocked. | Do not retry. For a block, show a call-the-emergency-number message. |
| `404` | The case id does not exist. | Drop it from the screen. |
| `409` | Not returned to this app today: it makes no lifecycle moves. Keep a generic handler. | Re-read the case. |
| `422` | A field is missing or out of range (for example a position outside Bengaluru). | Fix the request. |
| `429` | Too many wrong registration keys from one address. | Wait for `Retry-After` seconds. A correct app never sees this. |

Real examples of each, from the same run as everything above:

*400: feedback before the case is closed*

**Request**
```http
POST /api/cases/3/feedback
Authorization: Bearer <token>
Content-Type: application/json

{
  "rating": 5
}
```
**Response** `400`
```json
{
  "detail": "Feedback can be recorded once the case is closed"
}
```

*401: no token*

**Request**
```http
GET /api/cases
```
**Response** `401`
```json
{
  "detail": "Not authenticated"
}
```

*401: a bad or expired token*

**Request**
```http
GET /api/cases
Authorization: Bearer <token>
```
**Response** `401`
```json
{
  "detail": "This sign-in is not valid on the server"
}
```

*403: a case this install did not create*

**Request**
```http
GET /api/cases/2
Authorization: Bearer <token>
```
**Response** `403`
```json
{
  "detail": "Your role is not allowed to see this case"
}
```

*403: a blocked install*

**Request**
```http
GET /api/cases
Authorization: Bearer <token>
```
**Response** `403`
```json
{
  "detail": "This app install has been blocked"
}
```

*404: unknown case*

**Request**
```http
GET /api/cases/999999
Authorization: Bearer <token>
```
**Response** `404`
```json
{
  "detail": "Case 999999 not found"
}
```

*422: a position outside Bengaluru*

**Request**
```http
POST /api/cases
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": 40.0,
  "lng": 77.585,
  "source": "APP"
}
```
**Response** `422`
```json
{
  "detail": [
    {
      "type": "less_than_equal",
      "loc": [
        "body",
        "lat"
      ],
      "msg": "Input should be less than or equal to 13.25",
      "input": 40.0,
      "ctx": {
        "le": 13.25
      }
    }
  ]
}
```

*429: too many wrong registration keys*

**Request**
```http
POST /api/app/register
Content-Type: application/json

{
  "registration_key": "guess"
}
```
**Response** `429`
```json
{
  "detail": "Too many wrong registration keys. Try again later."
}
```


### 1.5 Live updates

Connect to `wss://<host>/ws?token=<token>` (the token goes in the query string because browsers and many mobile socket libraries cannot set headers on a WebSocket).
The app receives **`case` messages, only for cases its install created, and only the customer fields**, and **`notification` messages, only for its own inbox**
(section "Customer app"). It never receives chat, alerts, responders, stats, hospital beds or configuration messages. The server sends nothing else and ignores anything the app sends (a periodic ping text is fine as a keep-alive).

A `case` message when a bike has been assigned:

```json
{
  "type": "case",
  "case": {
    "id": 1,
    "code": "EMT-261222-0001",
    "status": "BIKE_ASSIGNED",
    "priority": "HIGH",
    "created_at": "2026-12-22T11:28:59.593+00:00",
    "bike": {
      "code": "B-JAY-3",
      "eta_min": 1.9,
      "crew_name": "Demo crew B-JAY-3",
      "contact_phone": "080-0000-0000",
      "registration_no": null,
      "lat": 12.930675309139938,
      "lng": 77.58804078769815
    },
    "ambulance": null
  }
}
```

Fields: `type` (always `case`); `case.id`; `case.code` (the code to read out to the caller); `case.status` (section 0); `case.priority` (`CRITICAL`, `HIGH` or `NORMAL`; it starts from the emergency type's rule, or `NORMAL` with no type, and a dispatcher may change it);
`case.created_at`; `case.bike` and `case.ambulance`, each `null` or `{"code", "eta_min"}`. `eta_min` is a straight-line estimate in minutes and becomes `null` once that vehicle has reached the scene or the patient is on board.

The feed ends with close code **4401** (token missing, bad or expired: refresh or register again) or **4403** (not allowed: the install is blocked). Reconnect with a back-off of a few seconds.
Nothing is replayed after a reconnect, so call `GET /api/cases` once when the feed reopens.

**In the hosted system the feed comes from Supabase Realtime, not `/ws`.** The hosted API runs as serverless functions, which cannot hold a
socket, so it publishes the same messages (same JSON, same filtering) to private Realtime channels. To listen:

1. `GET /api/realtime/token` with your bearer token returns `{"token": "<jwt>", "expires_in": 300, "topics": ["emt:..."]}`. `topics` is the list of channels
   you may join (your own and no others: `emt:responder:<id>` for a responder device, `emt:hospital:<id>` for a hospital, `emt:install:<actor>` for a
   customer install). `403` means this account has no live feed (blocked install, temporary password still to change); `401` means sign in again.
2. Open `wss://<project>.supabase.co/realtime/v1/websocket?apikey=<publishable key>&vsn=1.0.0` and, for each topic, send a `phx_join` on
   `realtime:<topic>` with `config: {"broadcast": {"self": false}, "presence": {"key": ""}, "private": true}` and `access_token: <token>`. A Supabase Realtime
   client library does the same with `realtime.setAuth(<token>)` and `channel(<topic>, {config: {private: true}})`. The publishable key is public by design;
   an app never holds any other Supabase key.
3. Each message arrives as the Broadcast event `emt` whose payload is the message described in this section.
4. Before the token expires (about 4 minutes in) call `GET /api/realtime/token` again and send the new token on each channel as an `access_token` event. A channel
   whose token expires without renewal is closed. Revoking an account (blocking an install, deactivating a user) takes effect within the 5-minute token life.
5. If a join fails (for example right after a brand-new project starts), wait a few seconds and join again with a fresh token. Nothing is replayed after a
   reconnect: reload with `GET /api/cases`.

### 1.6 What the customer app can never see

* Any case another install, a call-taker or a dispatcher created, in any call or on the live feed.
* Caller or patient details of any case (including its own: it sent them, the API never returns them), clinical data, vitals, the case history or timeline, chat, internal notes.
* Which hospital the patient is going to, or anything about a responder beyond the vehicle on its own case. While its case is open, each assigned
  vehicle (`bike`, `ambulance`) carries `code`, `eta_min`, `crew_name`, `contact_phone` and `registration_no`, plus `lat` and `lng` until that vehicle
  has arrived (then `null`). Once the case is over only `code` and `eta_min` (null) remain.
* Priorities set by others beyond the case's own `priority` field, SLA figures, alerts, other cases' duplicates, reports, the audit log, master data, other installs.

### 1.7 Customer data beyond the SOS (`/api/app/v1`)

Profile, consent, "Delete my data", medical records, bookings, payments, notifications and push devices. These follow the customer app's own
contract (EMT USER APP repo, `docs/API_CONTRACT.md` sections 2, 3, 5, 6 and 7) path for path, so the app's `API_BASE_URL` is `<dashboard>/api/app/v1`.
Same install token as above. Only `USER_APP` accounts may call them (staff get `403`), and each install sees only its own data. Field names are camelCase,
times are UTC with a zone (a time without one is refused), lists are `{ "data": [...] }`, and errors carry `message` (shown to the user) next to `detail`.
Tests: `backend/tests/test_customer_app.py`, `backend/tests/test_supabase_sign_in.py`.

| Area | Endpoints (all under `/api/app/v1`) |
|---|---|
| Phone sign-in | `POST /auth/supabase` `{ "accessToken": "<Supabase Auth access token>" }`, sent with the install's own token, after the app signs in by phone OTP through Supabase Auth. The token is checked against the project's public keys (ES256, `EMT_SUPABASE_URL`; nothing secret on this server). Returns `{ install_id, access_token, token_type, expires_at, phone, switched }`: use that `access_token` from then on, for REST, `/ws` and SOS alike. A first sign-in claims the install it comes from (what was saved before signing in stays); the same person on another phone gets their own account back (`switched: true`); another person on a phone that is already someone's gets a new account. A refused token: `403`; not set up: `503`. On sign-out the app drops the token and registers again. Bookings then carry the verified number |
| Account | `DELETE /me` erases the install's profile, consent, records, inbox and devices, removes personal details from its bookings, unlinks the phone sign-in, and switches the install off (its token stops working). SOS cases stay. `GET`, `PUT` and `DELETE /me/consent`; every change is kept in a consent log |
| Profile | `GET /me/patients`, `PUT /me/patients/{id}`, `DELETE /me/patients/{id}`; the same for `/me/emergency-contacts` (at most 5, 10-digit mobiles) and `/me/addresses`. Ids come from the phone; `PUT` is create-or-replace and `DELETE` succeeds if already gone. A family member's photo: `PUT /me/patients/{id}/photo` (multipart `photo`, JPG or PNG checked by content, 1 MB, create-or-replace), `GET` (raw image, `404` if none), `DELETE`; deleting the patient or the account deletes it. An SOS with `patient_ref` (that family member's id) gets a copy of the photo for the crew (`GET /api/cases/{id}/patient-photo`, clinical view and the responder or hospital on the case only) |
| Records | `GET /records`; `POST /records` (multipart `id, patientId, type, title, documentDate, notes, file`; create-or-return by id; JPG, PNG or PDF checked by content; 10 MB); `GET /records/{id}/file`; `PATCH /records/{id}` (sharing consent, logged, or an edit); `DELETE /records/{id}` |
| Services | `GET /services`: `{ data: [{ option, category, priceInr, priceUnit: "visit\|day", durationMinutes, active, updatedAt }] }`, every service in display order, paused ones too (`active: false`, the app hides them). Staff change prices and pause services on the Bookings page (`GET /api/services`, `PUT /api/services/{option}` `{ priceInr?, active? }`, permission `services.manage`: Admin and Operations; audited) |
| Bookings | `GET /bookings/slots?option=&date=` (the day in IST; fixed windows, at least an hour ahead, a week at most; empty for a paused service), `POST /bookings` (price copied from the current catalog; `expectedPriceInr`, if sent, must match it or `409`; a paused service: `409`; later price changes never touch a booking), `GET /bookings`, `PATCH /bookings/{id}` (reschedule), `POST /bookings/{id}/cancel` (no change within 2 hours of the start: `409`; optional body `{ reason, note? }`, each up to 200 characters: `reason` is one of `plansChanged`, `noLongerNeeded`, `bookedByMistake`, `wrongDetails`, `arrangedElsewhere`, `other`, and `note` is the customer's own words; staff see "who cancelled and why" on the Bookings page as `cancelledBy` (`customer` / `staff`) and `cancelReason`; the history keeps the reason without the customer's words, and erasing the account removes them), `POST /bookings/{id}/payment/order`, `POST /bookings/{id}/payment/verify`, `POST /bookings/{id}/feedback` `{ rating: 1-5, comment? }` (once, after the visit is over; otherwise `409`; returns the booking). A booking carries `feedback: { rating, comment, at }` or `null`; staff see it on the Bookings page |
| Inbox | `GET /notifications` (newest first; booking, payment and SOS events add entries). SOS entries (`type: "sos"`): received, responder on the way, responder arrived, ambulance on the way, on the way to hospital, reached the hospital, completed, cancelled, joined with another report; never clinical detail or the hospital's name; `route` is `/tracking/{case id}` while open and `/cases/{case id}` once over. An assignment the crew has not accepted yet adds none. When a visit ends, "How was our service?" asks for a rating, once (not for funeral services), `POST /notifications/{id}/read`, `POST /notifications/read-all`. Each new entry is also sent at once on the install's live feed (`/ws`) as `{ "type": "notification", "notification": { id, type, createdAt, title, body, route, read, announcement } }`, the same shape as the list. Nothing is replayed: load the list after every (re)connect. `announcement: true` marks an announcement from the control room: the app shows it as a pop-up until the user taps OK, then marks it read |
| Push | `POST /me/devices` (upsert), `DELETE /me/devices/{token}` |

**Doctors' side (dashboard).** `GET /api/patients?q=&case_id=&page=`, `GET /api/patients/{install}/{patient}`, `.../photo` and `GET /api/patients/{install}/records/{id}/file` need `patients.view` (doctors and admins). They show customers whose consent version is 2 or later, and only documents whose `sharedWithDoctorsAt` is set; anything else is `404`. Every profile or document opened is in the audit log (`PATIENT_ACCESS`). Files answer `503` while the file storage is unreachable: try again later.

Not yet: confirmed prices (the starting ones in `config.SERVICE_CATALOG` are placeholders until operations sets the real ones on the Bookings page), Razorpay orders, webhooks and refunds (only test payments,
and only in dev), sending push (needs the Firebase server credentials), encryption of stored files.

---

## 2. Rider (bike) app (role `RESPONDER`, vehicle type `BIKE`)

The rider app and the ambulance app use the same account type (`RESPONDER`) and the same endpoints. This section is the full reference; section 3 lists the
ambulance app's endpoints and what differs. A responder account is bound to **one** bike (or ambulance): it can read and change only that vehicle and the case it is on.

### 2.1 Signing in and refreshing the token

Apps cannot sign up. The dashboard team creates one login per vehicle on **Admin > Fleet > Create login** (the username is the vehicle code, for example
`B-JAY-2`) and gives the username and password to the crew. A vehicle login keeps that password, also after an admin resets it (the old one stops
working at once). Only a person's account is forced to change a temporary password: then every other call returns `403` with the header
`X-Must-Change-Password: 1` until `POST /api/me/password` succeeds; an app should still handle that answer.

#### `POST /api/auth/login`

Sign in. The token lasts 12 hours. After 5 wrong passwords in a row the account is locked for 5 minutes (`429` with `Retry-After`). After 30 failed sign-ins from one address within 10 minutes that address waits (`429` with `Retry-After`). A deactivated account gets the same `401` as a wrong password.

**Request**
```http
POST /api/auth/login
Content-Type: application/json

{
  "username": "B-JAY-2",
  "password": "<the account's password>"
}
```
**Response** `200`
```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_at": "2026-12-22T23:29:02.135+00:00",
  "must_change_password": false,
  "user": {
    "id": 8,
    "username": "B-JAY-2",
    "display_name": "B-JAY-2 device (demo)",
    "role": "RESPONDER",
    "responder_id": 2,
    "hospital_id": null,
    "actor": "bike:B-JAY-2",
    "must_change_password": false,
    "permissions": [
      "announcements.read",
      "attendance.self",
      "... 12 more"
    ]
  }
}
```


A **rider** can sign in with their phone number instead, once the admin has added them on **Admin > Riders** and put them on a bike:

#### `POST /api/auth/otp/request`

Ask for a rider's one-time code by SMS. The answer is the same for a number that is not registered. A code lasts 5 minutes and 5 wrong tries; a new one replaces it. At most one per 30 seconds and 5 per hour for one number (`429` with `Retry-After`). `400`: not a mobile number. `503`: no SMS service is set up, so use the bike code and password. `dev_code` exists only on a development server without SMS.

**Request**
```http
POST /api/auth/otp/request
Content-Type: application/json

{
  "phone": "90000 00001"
}
```
**Response** `200`
```json
{
  "ok": true,
  "expires_in_sec": 300,
  "resend_after_sec": 30,
  "dev_code": "770996"
}
```


#### `POST /api/auth/otp/verify`

Sign in with that code. The answer has the same shape as `login`: the rider acts as their bike (`actor`, `responder_id`), and `user.rider` says who it is. Ambulance crew sign in the same way and act as their ambulance (section 3.4). `401`: wrong or expired code. The token stops working (`401`) as soon as an admin deactivates the rider or moves them to another vehicle.

**Request**
```http
POST /api/auth/otp/verify
Content-Type: application/json

{
  "phone": "90000 00001",
  "code": "770996"
}
```
**Response** `200`
```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_at": "2026-12-22T23:29:02.230+00:00",
  "must_change_password": false,
  "user": {
    "id": 8,
    "username": "B-JAY-2",
    "display_name": "B-JAY-2 device (demo)",
    "role": "RESPONDER",
    "responder_id": 2,
    "hospital_id": null,
    "actor": "bike:B-JAY-2",
    "must_change_password": false,
    "rider": {
      "id": 1,
      "name": "Demo Rider"
    },
    "permissions": [
      "announcements.read",
      "attendance.self",
      "... 12 more"
    ]
  }
}
```


Or with a **Firebase phone sign-in**, where Firebase sends the SMS instead of this server:

#### `POST /api/auth/firebase`

Sign in with a Firebase phone sign-in. The app signs in by phone through Firebase Authentication (Firebase sends the SMS and checks the code), asks Firebase for the ID token (`getIdToken`) and sends it here. The answer has the same shape as `otp/verify`. The server checks that the token was signed by Google for EMT's Firebase project, is unexpired, comes from a phone sign-in, and that the code was entered at most 30 days ago; the phone number is read from the token, never from the request. While the dashboard token (12 hours) can still be refreshed, use `POST /api/auth/refresh`; after that, send a fresh ID token here again, so the crew gets a new SMS about once in 30 days. `401`: the token is not acceptable or the sign-in is older than 30 days: sign out of Firebase and ask for a new code. `403`: the number is not an active rider or crew member with a vehicle login. `429` with `Retry-After`: 20 refused sign-ins from one address in 10 minutes. `503`: the server has no Firebase project set (`EMT_FIREBASE_PROJECT_ID`).

**Request**
```http
POST /api/auth/firebase
Content-Type: application/json

{
  "id_token": "<the Firebase ID token>"
}
```
**Response** `200`
```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_at": "2026-12-22T23:29:03.732+00:00",
  "must_change_password": false,
  "user": {
    "id": 8,
    "username": "B-JAY-2",
    "display_name": "B-JAY-2 device (demo)",
    "role": "RESPONDER",
    "responder_id": 2,
    "hospital_id": null,
    "actor": "bike:B-JAY-2",
    "must_change_password": false,
    "rider": {
      "id": 1,
      "name": "Demo Rider"
    },
    "permissions": [
      "announcements.read",
      "attendance.self",
      "... 12 more"
    ]
  }
}
```


#### `POST /api/auth/refresh`

Swap a still-valid token for a fresh one, for example every few hours or at the start of each shift. After it expires, sign in again with the password.


#### `POST /api/auth/logout`

Sign out: this token stops working at once. Other phones signed in to the same vehicle stay signed in. An admin's password reset of the vehicle login ends the sessions signed in with the old password; a rider's phone-code sign-in is not ended by it.

### 2.2 Order of calls through a case

1. **Start of shift:** sign in, `GET /api/me` (note `responder_id`), open the live feed (2.5), `POST /api/responders/{responder_id}/status` `{"status": "AVAILABLE"}`, start sending locations.
2. **Offered a case:** the live feed delivers a `case` message with `status` `BIKE_ASSIGNED` and `bike_id` equal to your `responder_id` (or poll `GET /api/cases`). You have the accept timeout (60 s by default, an admin setting) to answer; after that the dispatcher system takes the case back. If you decline (move it to `TRIAGED`), the answer shows the case as `TRIAGED` with no bike: it has left you, and the system offers it to the next nearest bike.
3. **Accept or decline:** accept with `POST /api/cases/{id}/transition` `{"to": "BIKE_EN_ROUTE"}`; decline with `{"to": "TRIAGED"}` and a `note`. A declined case goes back to dispatch and is offered to the next bike; you are not offered it again.
4. **On scene:** `{"to": "BIKE_ON_SCENE"}`.
5. **Assessment:** `POST .../vitals` (repeat as often as readings change), `POST .../patient`, `POST .../clinical` (assessment note and the specialty the patient needs), and `POST .../chat` to talk to dispatch, the doctor and the hospital.
6. **Treated here:** `{"to": "CLOSED_NO_TRANSPORT"}`. **Needs transport:** `{"to": "AMBULANCE_REQUESTED"}`. Dispatch assigns an ambulance and a hospital; you stay with the patient until the ambulance has picked them up.
7. The rest (ambulance en route, pickup, at hospital, handover, closure) is done by the ambulance crew, the hospital and dispatch (sections 3 and 4). Your feed keeps showing the case.

### 2.3 Endpoints the rider app may call

Not for bike riders: `GET /api/crew/me`, `POST /api/crew/shift/start`, `POST /api/crew/shift/end`, `GET /api/crew/checklist/template` and
`POST /api/crew/checklist` are for ambulance crew (section 3.4). A bike rider calling them gets `409` with `code` `NOT_CREW`.

#### `GET /api/me`

Who this token is. For a responder `responder_id` is the vehicle you act for.

**Request**
```http
GET /api/me
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 9,
  "username": "B-JAY-3",
  "display_name": "B-JAY-3 device (demo)",
  "role": "RESPONDER",
  "responder_id": 3,
  "hospital_id": null,
  "actor": "bike:B-JAY-3",
  "must_change_password": false,
  "permissions": [
    "announcements.read",
    "attendance.self",
    "... 12 more"
  ]
}
```


#### `POST /api/me/password`

Change your own password (required after the first sign-in or an admin reset). Minimum 12 characters, different from the current one. A wrong current password counts towards the lockout.

**Request**
```http
POST /api/me/password
Authorization: Bearer <token>
Content-Type: application/json

{
  "current_password": "wrong",
  "new_password": "a-new-long-password"
}
```
**Response** `400`
```json
{
  "detail": "The current password is wrong"
}
```


#### `POST /api/me/push-token`

Ask for a push message on this phone when your vehicle is offered a case, so a closed app can be woken. `token` is the Firebase Installation ID of the app (`onRegistered`), not the older registration token. Call it after each sign-in and whenever Firebase changes it. The message says only that there is an emergency and its priority (`data`: `type` `offer`, `case_id`); read the case from the API. Android channel `emergency_push`, sound `offer_alarm`, tag `offer`. `enabled` is `false` while the server has no Firebase project.

**Request**
```http
POST /api/me/push-token
Authorization: Bearer <token>
Content-Type: application/json

{
  "token": "<the Firebase Installation ID>"
}
```
**Response** `200`
```json
{
  "ok": true,
  "enabled": false
}
```


#### `POST /api/me/push-token/remove`

No more push messages to this phone. Call it before signing out.

**Request**
```http
POST /api/me/push-token/remove
Authorization: Bearer <token>
Content-Type: application/json

{
  "token": "<the Firebase Installation ID>"
}
```
**Response** `200`
```json
{
  "ok": true
}
```


#### `POST /api/responders/{responder_id}/sos`

The rider or crew is in danger. Dispatch gets a critical `RESPONDER_SOS` alert at once, with the vehicle, the rider, the case it is on and the position. Send `lat`/`lng` (and `accuracy_m`) when the phone has a fix; leave both out when it has none and the vehicle's last known position is used: an SOS is never refused for its position. `note` is optional (300 characters). One open SOS per vehicle: pressing again answers `200` with the same SOS and only updates its position. `status` is `SENT`, then `ACKNOWLEDGED` (the control room has seen it: `acknowledged_by`, `acknowledged_at`), then `RESOLVED` (`resolved_by`, `resolution`). EMT's own vehicles only: a partner ambulance (`operator` `PARTNER`) gets `403` and nothing is recorded; its crew calls the control room. Each change also arrives on the live feed as an `sos` message (section 2.5). `GET /api/meta` gives `control_room_phone` (or `null`) for a "Call control room" button.

**Request**
```http
POST /api/responders/2/sos
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": 12.9352,
  "lng": 77.6245,
  "accuracy_m": 9,
  "note": "Crowd turning hostile"
}
```
**Response** `201`
```json
{
  "id": 1,
  "responder_id": 2,
  "rider_id": null,
  "raised_by": "bike:B-JAY-2",
  "case_id": null,
  "lat": 12.9352,
  "lng": 77.6245,
  "accuracy_m": 9.0,
  "note": "Crowd turning hostile",
  "created_at": "2026-12-22T11:29:04.292+00:00",
  "alert_id": 2,
  "resolved_at": null,
  "resolved_by": null,
  "resolution": null,
  "responder_code": "B-JAY-2",
  "responder_type": "BIKE",
  "rider_name": null,
  "case_code": null,
  "acknowledged_at": null,
  "acknowledged_by": null,
  "escalation_level": 0,
  "open": true,
  "status": "SENT"
}
```


#### `GET /api/responders/{responder_id}/sos`

This vehicle's SOS history, newest first (50 at most).

**Request**
```http
GET /api/responders/2/sos
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 1,
    "responder_id": 2,
    "rider_id": null,
    "raised_by": "bike:B-JAY-2",
    "case_id": null,
    "lat": 12.9352,
    "lng": 77.6245,
    "accuracy_m": 9.0,
    "note": "Crowd turning hostile",
    "created_at": "2026-12-22T11:29:04.292+00:00",
    "alert_id": 2,
    "resolved_at": null,
    "resolved_by": null,
    "resolution": null,
    "responder_code": "B-JAY-2",
    "responder_type": "BIKE",
    "rider_name": null,
    "case_code": null,
    "acknowledged_at": null,
    "acknowledged_by": null,
    "escalation_level": 0,
    "open": true,
    "status": "SENT"
  }
]
```


#### `POST /api/responders/{responder_id}/sos/{sos_id}/cancel`

The crew is safe after all, or pressed SOS by mistake: closes the SOS and its alert (`resolution` "Cancelled by the crew").

**Request**
```http
POST /api/responders/2/sos/1/cancel
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 1,
  "responder_id": 2,
  "rider_id": null,
  "raised_by": "bike:B-JAY-2",
  "case_id": null,
  "lat": 12.9352,
  "lng": 77.6245,
  "accuracy_m": 9.0,
  "note": "Crowd turning hostile",
  "created_at": "2026-12-22T11:29:04.292+00:00",
  "alert_id": 2,
  "resolved_at": "2026-12-22T11:29:04.330+00:00",
  "resolved_by": "bike:B-JAY-2",
  "resolution": "Cancelled by the crew",
  "responder_code": "B-JAY-2",
  "responder_type": "BIKE",
  "rider_name": null,
  "case_code": null,
  "acknowledged_at": null,
  "acknowledged_by": null,
  "escalation_level": 0,
  "open": false,
  "status": "RESOLVED"
}
```


#### `GET /api/responders/{responder_id}/assignments`

This vehicle's mission history, newest first: one row per assignment, from the offer until the vehicle was released, the same on any phone. Times and how it ended only: no patient, caller or clinical data (`emergency_type` is added only for staff with clinical view). `limit` 1 to 200, default 50; page back with `before_id`, the last row's `assignment_id`. Another vehicle's history is `403`.

`result`: `ACTIVE` (still on it), `HANDED_OVER` (patient picked up by the ambulance; for an ambulance, handed over at the hospital), `CLOSED_ON_SCENE` (with `outcome`), `DECLINED` (the vehicle said no), `WITHDRAWN` (no answer in time, or dispatch took it back), `CANCELLED` (cancelled or a duplicate), `ENDED` (anything else). `completed` is true for `HANDED_OVER` and `CLOSED_ON_SCENE`. `on_scene_at` is for bikes only; times are `null` when that step did not happen during this assignment.

**Request**
```http
GET /api/responders/2/assignments
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "assignment_id": 2,
    "case_id": 1,
    "case_code": "EMT-261222-0001",
    "priority": "HIGH",
    "area": "Jayanagar",
    "ward": null,
    "offered_at": "2026-12-22T11:29:00.346+00:00",
    "accepted_at": "2026-12-22T11:29:00.515+00:00",
    "on_scene_at": "2026-12-22T11:29:00.661+00:00",
    "picked_up_at": "2026-12-22T11:29:01.619+00:00",
    "ended_at": "2026-12-22T11:29:01.619+00:00",
    "result": "HANDED_OVER",
    "completed": true,
    "outcome": null
  }
]
```


#### `GET /api/me/attendance`

Attendance belongs to a person, so it needs a phone sign-in; a vehicle's password gets `409 NOT_A_PERSON`. `missing_details` lists what the dashboard team must still enter (ID proof, and a valid driving licence for riders and drivers); while it is not empty, checking in and going `AVAILABLE` are refused with `409 DETAILS_MISSING`. `open` is the current check-in or `null`; `recent` the last 14 records, with `review` (`APPROVED`, `REJECTED` or `null`) and `review_note`.

**Request**
```http
GET /api/me/attendance
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "person": {
    "id": 1,
    "name": "Demo Rider",
    "crew_role": "RIDER"
  },
  "missing_details": [],
  "open": null,
  "recent": [
    {
      "id": 1,
      "rider_id": 1,
      "name": "Demo Rider",
      "crew_role": "RIDER",
      "responder_id": 2,
      "responder_code": "B-JAY-2",
      "operator": "OWN",
      "partner_name": null,
      "area": "Jayanagar",
      "day": "2026-12-22",
      "review": null,
      "review_note": null,
      "reviewed_at": null,
      "check_in": {
        "at": "2026-12-22T11:29:04.134+00:00",
        "lat": 12.925,
        "lng": 77.5938,
        "accuracy_m": 12.0,
        "distance_km": 1.08
      },
      "check_out": {
        "at": "2026-12-22T11:29:04.167+00:00",
        "lat": 12.925,
        "lng": 77.5938,
        "accuracy_m": null,
        "distance_km": 1.08
      },
      "open": false,
      "hours": 0.0,
      "flags": [],
      "needs_review": false
    }
  ]
}
```

**Request**
```http
GET /api/me/attendance
Authorization: Bearer <token>
```
**Response** `409`
```json
{
  "detail": "Sign in with your phone number to mark attendance. The vehicle's password does not say who you are.",
  "code": "NOT_A_PERSON"
}
```


#### `POST /api/me/attendance/check-in`

Start work. `multipart/form-data`: `photo` (a selfie, JPG or PNG, 5 MB) and, when the phone has a position, `lat`, `lng` and `accuracy_m`. Never refused for the place: more than 5 km from the vehicle's area, or no position, only adds to `flags` (`FAR_IN`, `NO_LOCATION_IN`, and the same with `_OUT`) for operations to review. Already checked in answers `200` with that record, so it is safe to repeat. `day` is the India-time date; a night shift belongs to the day it started.

**Request**
```http
POST /api/me/attendance/check-in
Authorization: Bearer <token>
```
**Response** `201`
```json
{
  "id": 1,
  "rider_id": 1,
  "name": "Demo Rider",
  "crew_role": "RIDER",
  "responder_id": 2,
  "responder_code": "B-JAY-2",
  "operator": "OWN",
  "partner_name": null,
  "area": "Jayanagar",
  "day": "2026-12-22",
  "review": null,
  "review_note": null,
  "reviewed_at": null,
  "check_in": {
    "at": "2026-12-22T11:29:04.134+00:00",
    "lat": 12.925,
    "lng": 77.5938,
    "accuracy_m": 12.0,
    "distance_km": 1.08
  },
  "check_out": null,
  "open": true,
  "hours": null,
  "flags": [],
  "needs_review": false
}
```


#### `POST /api/me/attendance/check-out`

End work: the same fields. `409 NOT_CHECKED_IN` when there is nothing open. A check-in left open for more than 16 hours counts as a forgotten check-out (`NO_CHECK_OUT`, `hours` `null`) and the next check-in starts a new record.

**Request**
```http
POST /api/me/attendance/check-out
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 1,
  "rider_id": 1,
  "name": "Demo Rider",
  "crew_role": "RIDER",
  "responder_id": 2,
  "responder_code": "B-JAY-2",
  "operator": "OWN",
  "partner_name": null,
  "area": "Jayanagar",
  "day": "2026-12-22",
  "review": null,
  "review_note": null,
  "reviewed_at": null,
  "check_in": {
    "at": "2026-12-22T11:29:04.134+00:00",
    "lat": 12.925,
    "lng": 77.5938,
    "accuracy_m": 12.0,
    "distance_km": 1.08
  },
  "check_out": {
    "at": "2026-12-22T11:29:04.167+00:00",
    "lat": 12.925,
    "lng": 77.5938,
    "accuracy_m": null,
    "distance_km": 1.08
  },
  "open": false,
  "hours": 0.0,
  "flags": [],
  "needs_review": false
}
```


#### `GET /api/me/roster`

The signed-in person's planned shifts from the dashboard's roster, for the next 14 days, earliest first; shifts that are over are left out. Like attendance it needs a phone sign-in (a vehicle's password gets `409 NOT_A_PERSON`). The three shifts and their times are set on the dashboard (placeholders 06:00-14:00, 14:00-22:00, 22:00-06:00, India time); a night shift belongs to the day it starts, so `ends` can be the next day. `now` is `true` for a shift that is running. The plan is for information: checking in is never refused for being off the plan.

**Request**
```http
GET /api/me/roster
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "person": { "id": 1, "name": "Demo Rider", "crew_role": "RIDER" },
  "vehicle": "B-JAY-1",
  "shifts": [
    { "day": "2027-01-06", "shift": 3, "name": "22:00-06:00", "starts": "2027-01-06T22:00:00+05:30", "ends": "2027-01-07T06:00:00+05:30", "now": true },
    { "day": "2027-01-08", "shift": 1, "name": "06:00-14:00", "starts": "2027-01-08T06:00:00+05:30", "ends": "2027-01-08T14:00:00+05:30", "now": false }
  ]
}
```


#### `POST /api/me/photo`

Add or replace the profile photo, so the dashboard team can see who has the vehicle. `multipart/form-data` with one field, `photo` (JPG or PNG, 4 MB). After a phone sign-in the photo is the person's own: the driver and the paramedic of one ambulance, or two riders of one bike, each keep theirs, and admins see it under Riders and crew. A bike signed in with its password keeps one photo for the account, which admins see in the account's profile.

**Request**
```http
POST /api/me/photo
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "photo_at": "2026-12-22T11:29:04.213+00:00"
}
```


#### `GET /api/me/photo`

The photo itself, as the image file: the person's after a phone sign-in, otherwise the account's. `404` when there is none yet.


#### `GET /api/meta`

Status and priority names and the lifecycle table.

**Request**
```http
GET /api/meta
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "statuses": [
    "NEW",
    "TRIAGED",
    "... 13 more"
  ],
  "priorities": [
    "CRITICAL",
    "HIGH",
    "... 1 more"
  ],
  "emergency_types": [
    {
      "code": "NOT_BREATHING",
      "label": "Not breathing"
    },
    {
      "code": "BREATHING_DIFFICULTY",
      "label": "Breathing difficulty"
    },
    "... 10 more"
  ],
  "transitions": {
    "NEW": [
      "CANCELLED",
      "DUPLICATE",
      "... 1 more"
    ],
    "TRIAGED": [
      "AMBULANCE_REQUESTED",
      "BIKE_ASSIGNED",
      "... 2 more"
    ],
    "BIKE_ASSIGNED": [
      "BIKE_EN_ROUTE",
      "CANCELLED",
      "... 2 more"
    ],
    "BIKE_EN_ROUTE": [
      "BIKE_ON_SCENE",
      "CANCELLED",
      "... 1 more"
    ],
    "BIKE_ON_SCENE": [
      "AMBULANCE_REQUESTED",
      "CLOSED_NO_TRANSPORT"
    ],
    "AMBULANCE_REQUESTED": [
      "AMBULANCE_ASSIGNED",
      "CANCELLED",
      "... 1 more"
    ],
    "AMBULANCE_ASSIGNED": [
      "AMBULANCE_EN_ROUTE",
      "AMBULANCE_REQUESTED",
      "... 2 more"
    ],
    "AMBULANCE_EN_ROUTE": [
      "CANCELLED",
      "PATIENT_PICKED_UP"
    ],
    "PATIENT_PICKED_UP": [
      "AT_HOSPITAL"
    ],
    "AT_HOSPITAL": [
      "HANDED_OVER"
    ],
    "HANDED_OVER": [
      "CLOSED"
    ]
  },
  "control_room_phone": null
}
```


#### `POST /api/responders/{responder_id}/location`

Report this vehicle's position. Only your own `responder_id` is accepted. How often: see section 0.

**Request**
```http
POST /api/responders/2/location
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": 12.9275,
  "lng": 77.5862
}
```
**Response** `200`
```json
{
  "id": 2,
  "code": "B-JAY-2",
  "type": "BIKE",
  "area_id": 1,
  "lat": 12.9275,
  "lng": 77.5862,
  "status": "BUSY",
  "current_case_id": 1,
  "last_seen": "2026-12-22T11:29:00.619+00:00",
  "registration_no": null,
  "ambulance_level": null,
  "operator": "OWN",
  "partner_id": null,
  "active": 1,
  "crew_name": "Demo crew B-JAY-2",
  "contact_phone": "080-0000-0000",
  "ownership": "OWNED",
  "rented_from": null,
  "rent_until": null,
  "area": "Jayanagar",
  "case_code": "EMT-261222-0001",
  "partner": null,
  "location_age_sec": 0,
  "stale": false
}
```


#### `POST /api/responders/{responder_id}/location-status`

Say whether this vehicle can be located: `{"state": "OFF"}` when location, or the app's permission to use it, is switched off on the phone; `NO_FIX` when it is on but has no position; `OK` when it works again. Send it when the state changes. Only your own `responder_id`. While an ambulance must be tracked (from accepting a case until the hospital takes the patient over), `OFF` raises the `AMBULANCE_LOCATION_OFF` alert for dispatch at once, naming the crew member, and `OFF` and `OK` go in the case's history. Separately, an ambulance that sends no position for 2 minutes in that time raises `AMBULANCE_NOT_TRACKED`. Answer: {"ok": true}.

#### `POST /api/responders/{responder_id}/status`

Go on shift (`AVAILABLE`) or off shift (`OFFLINE`). Only your own vehicle. A vehicle on a case cannot go offline. The dashboard keeps a shift record of it for operations: send `lat`, `lng` and `accuracy_m` when the phone has a position (anywhere on earth; never refused for the place), and with `OFFLINE` a `note` of at least 3 characters about the shift, which the crew must write before they can end it (`409 NOTE_NEEDED` without it). The time is the server's.

**Request**
```http
POST /api/responders/2/status
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "OFFLINE"
}
```
**Response** `409`
```json
{
  "detail": "Write a short note about your shift to end it.",
  "code": "NOTE_NEEDED"
}
```

**Request**
```http
POST /api/responders/2/status
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "OFFLINE",
  "note": "Two cases today, fuel is low",
  "lat": 12.9301,
  "lng": 77.5812,
  "accuracy_m": 8
}
```
**Response** `200`
```json
{
  "id": 2,
  "code": "B-JAY-2",
  "type": "BIKE",
  "area_id": 1,
  "lat": 12.9275,
  "lng": 77.5862,
  "status": "OFFLINE",
  "current_case_id": null,
  "last_seen": "2026-12-22T11:29:00.619+00:00",
  "registration_no": null,
  "ambulance_level": null,
  "operator": "OWN",
  "partner_id": null,
  "active": 1,
  "crew_name": "Demo crew B-JAY-2",
  "contact_phone": "080-0000-0000",
  "ownership": "OWNED",
  "rented_from": null,
  "rent_until": null,
  "area": "Jayanagar",
  "case_code": null,
  "partner": null,
  "location_age_sec": 1,
  "stale": false
}
```

**Request**
```http
POST /api/responders/2/status
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "AVAILABLE",
  "lat": 12.9301,
  "lng": 77.5812,
  "accuracy_m": 8
}
```
**Response** `200`
```json
{
  "id": 2,
  "code": "B-JAY-2",
  "type": "BIKE",
  "area_id": 1,
  "lat": 12.9275,
  "lng": 77.5862,
  "status": "AVAILABLE",
  "current_case_id": null,
  "last_seen": "2026-12-22T11:29:00.619+00:00",
  "registration_no": null,
  "ambulance_level": null,
  "operator": "OWN",
  "partner_id": null,
  "active": 1,
  "crew_name": "Demo crew B-JAY-2",
  "contact_phone": "080-0000-0000",
  "ownership": "OWNED",
  "rented_from": null,
  "rent_until": null,
  "area": "Jayanagar",
  "case_code": null,
  "partner": null,
  "location_age_sec": 1,
  "stale": false
}
```



#### `GET /api/me/duty`

This vehicle's shift records: `open` (null when offline) and the last 14, newest first. Each has `start` and `end` with the time, the position and its distance from the centre of the vehicle's area, the `hours` and the `note`. `end_reason` is `ENDED_BY_CREW`, or says who else took the vehicle offline (`SET_OFFLINE_BY_STAFF`, `VEHICLE_DEACTIVATED`, `APP_DISCONNECTED`, `VEHICLE_NOT_READY`).

**Request**
```http
GET /api/me/duty
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "open": {
    "id": 1,
    "responder_id": 2,
    "responder_code": "B-JAY-2",
    "responder_type": "BIKE",
    "area": "Jayanagar",
    "rider_id": null,
    "person": null,
    "crew_role": null,
    "day": "2026-12-22",
    "start": {
      "at": "2026-12-22T11:29:01.978+00:00",
      "by": "bike:B-JAY-2",
      "lat": 12.9301,
      "lng": 77.5812,
      "accuracy_m": 8.0,
      "distance_km": 0.63
    },
    "end": null,
    "open": true,
    "hours": 0.0,
    "end_reason": null,
    "note": null
  },
  "recent": [
    {
      "id": 1,
      "responder_id": 2,
      "responder_code": "B-JAY-2",
      "responder_type": "BIKE",
      "area": "Jayanagar",
      "rider_id": null,
      "person": null,
      "crew_role": null,
      "day": "2026-12-22",
      "start": {
        "at": "2026-12-22T11:29:01.978+00:00",
        "by": "bike:B-JAY-2",
        "lat": 12.9301,
        "lng": 77.5812,
        "accuracy_m": 8.0,
        "distance_km": 0.63
      },
      "end": null,
      "open": true,
      "hours": 0.0,
      "end_reason": null,
      "note": null
    }
  ]
}
```


#### `GET /api/responders`

A responder device gets a list holding only its own record (position, status, current case).

**Request**
```http
GET /api/responders
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 2,
    "code": "B-JAY-2",
    "type": "BIKE",
    "area_id": 1,
    "lat": 12.9275,
    "lng": 77.5862,
    "status": "BUSY",
    "current_case_id": 1,
    "last_seen": "2026-12-22T11:29:00.619+00:00",
    "registration_no": null,
    "ambulance_level": null,
    "operator": "OWN",
    "partner_id": null,
    "active": 1,
    "crew_name": "Demo crew B-JAY-2",
    "contact_phone": "080-0000-0000",
    "ownership": "OWNED",
    "rented_from": null,
    "rent_until": null,
    "area": "Jayanagar",
    "case_code": "EMT-261222-0001",
    "partner": null,
    "location_age_sec": 0,
    "stale": false
  }
]
```


#### `GET /api/hospitals`

The hospitals, their beds and specialties (read only), for showing where a patient is going.

**Request**
```http
GET /api/hospitals
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 7,
    "name": "Electronic City Care (demo)",
    "area_id": 10,
    "lat": 12.849,
    "lng": 77.665,
    "beds_available": 5,
    "beds_updated_at": "2026-12-22T11:28:59.289+00:00",
    "phone": "080-0000-0000",
    "partner": 0,
    "active": 1,
    "area": "Electronic City",
    "specialty_list": [
      {
        "id": 3,
        "name": "General"
      },
      {
        "id": 1,
        "name": "Trauma"
      }
    ],
    "specialty_ids": [
      3,
      1
    ],
    "specialties": "General,Trauma",
    "bed_age_min": 0.0,
    "beds_stale": false,
    "bed_stale_after_min": 120.0
  },
  {
    "id": 5,
    "name": "Hebbal North Hospital (demo)",
    "area_id": 6,
    "lat": 13.041,
    "lng": 77.592,
    "beds_available": 7,
    "beds_updated_at": "2026-12-22T11:28:59.289+00:00",
    "phone": "080-0000-0000",
    "partner": 0,
    "active": 1,
    "area": "Hebbal",
    "specialty_list": [
      {
        "id": 2,
        "name": "Cardiac"
      },
      {
        "id": 3,
        "name": "General"
      },
      "... 1 more"
    ],
    "specialty_ids": [
      2,
      3,
      "... 1 more"
    ],
    "specialties": "Cardiac,General,Trauma",
    "bed_age_min": 0.0,
    "beds_stale": false,
    "bed_stale_after_min": 120.0
  },
  "... 5 more"
]
```


#### `GET /api/announcements`

The current announcements the admin sent to your kind of app (a bike sees those for the biker app, an ambulance those for the ambulance app), newest first. Read it when the app opens. While the live feed is open a new one arrives as `{"type": "announcement", "action": "new", "announcement": {...}}`, and `"action": "withdrawn"` with only the `id` means: stop showing it.

**Request**
```http
GET /api/announcements
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 1,
    "title": "Demo: road closed near the base",
    "body": "Demo message. Use the service road until 6 pm.",
    "created_at": "2026-12-22T11:29:01.120+00:00"
  }
]
```


#### `GET /api/cases`

The case you are on, as a list of zero or one. Use it after reconnecting.

**Request**
```http
GET /api/cases
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 1,
    "code": "EMT-261222-0001",
    "status": "BIKE_ASSIGNED",
    "priority": "HIGH",
    "source": "APP",
    "caller_name": "Test Caller",
    "caller_phone": "9000000000",
    "description": "Elderly man collapsed, struggling to breathe",
    "lat": 12.926,
    "lng": 77.585,
    "area_id": 1,
    "ward_id": null,
    "bike_id": 3,
    "ambulance_id": null,
    "hospital_id": null,
    "created_at": "2026-12-22T11:28:59.593+00:00",
    "updated_at": "2026-12-22T11:28:59.981+00:00",
    "closed_at": null,
    "duplicate_of": null,
    "created_by": "user-app:install-999cd5f3",
    "needed_specialty_id": null,
    "assessment_note": null,
    "outcome": null,
    "outcome_note": null,
    "outcome_by": null,
    "outcome_at": null,
    "feedback_rating": null,
    "feedback_comment": null,
    "feedback_by": null,
    "feedback_at": null,
    "patient_name": null,
    "patient_age": null,
    "patient_age_approx": 0,
    "patient_sex": null,
    "patient_conditions": null,
    "patient_allergies": null,
    "patient_phone": null,
    "emergency_type": "BREATHING_DIFFICULTY",
    "auto_priority": "HIGH",
    "doctor_decision": null,
    "doctor_decision_by": null,
    "doctor_decision_at": null,
    "doctor_decision_note": null,
    "doctor_forwarded_at": null,
    "caller_lat": null,
    "caller_lng": null,
    "caller_accuracy_m": null,
    "caller_located_at": null,
    "deleted_at": null,
    "deleted_by": null,
    "delete_reason": null,
    "area": "Jayanagar",
    "ward": null,
    "ward_number": null,
    "bike_code": "B-JAY-3",
    "ambulance_code": null,
    "hospital_name": null,
    "duplicate_of_code": null,
    "needed_specialty": null,
    "bucket": "responding",
    "is_active": true,
    "needs_dispatcher": false,
    "doctor_wait_until": null,
    "sla": {
      "elapsed_min": 0.0,
      "assigned_at": "2026-12-22T11:28:59.981+00:00",
      "on_scene_at": null,
      "assign_min": 0.0,
      "on_scene_min": 0.0,
      "assign_target_min": 2.0,
      "on_scene_target_min": 8.0,
      "assign_breached": false,
      "on_scene_breached": false
    },
    "cancelled_by_caller": false,
    "cancel_reason": null,
    "duplicate_suggestions": 0,
    "prealert": null,
    "hospital_suggestion": null
  }
]
```


#### `GET /api/cases/{case_id}`

The full case you are on: caller and patient details, vitals, assessment, timeline, chat. Only while you are assigned to it; anything else is `403`.

**Request**
```http
GET /api/cases/1
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_ASSIGNED",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 3,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:28:59.981+00:00",
  "area": "Jayanagar",
  "bike_code": "B-JAY-3",
  "is_active": true,
  "events": [
    {
      "id": 5,
      "case_id": 1,
      "at": "2026-12-22T11:28:59.981+00:00",
      "from_status": "TRIAGED",
      "to_status": "BIKE_ASSIGNED",
      "actor": "dispatcher:asha",
      "note": "Assigned B-JAY-3",
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 4 earlier"
  ],
  "...": "64 more fields"
}
```


#### `GET /api/cases/{case_id}/photos/{photo_id}`

A photo the caller added from the customer app (raw JPG or PNG). The case lists them in `caller_photos` (`id`, `mime_type`, `size_bytes`, `at`). For staff with clinical view and the hospital on the case. Not for any vehicle (decided 28 Dec 2026): a bike or an ambulance gets `403` here, and `caller_photos` is always `[]` in what it is sent.


#### `GET /api/cases/{case_id}/patient-photo`

The patient's photo from the caller's family profile (raw JPG or PNG), copied when the SOS was raised, so the crew can recognise them. The case has `patient_photo` (`mime_type`, `size_bytes`, `at`) when there is one, else `null` (and this route is `404`). Only while you are on the case.


#### `POST /api/cases/{case_id}/transition`

Move the case along the lifecycle. A rider may make only the moves in the table below; any other target is `403`, an edge the lifecycle does not have is `409`.

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "TRIAGED",
  "note": "Vehicle puncture"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "TRIAGED",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:00.323+00:00",
  "area": "Jayanagar",
  "is_active": true,
  "events": [
    {
      "id": 6,
      "case_id": 1,
      "at": "2026-12-22T11:29:00.323+00:00",
      "from_status": "BIKE_ASSIGNED",
      "to_status": "TRIAGED",
      "actor": "bike:B-JAY-3",
      "note": "Vehicle puncture",
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 5 earlier"
  ],
  "...": "66 more fields"
}
```

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "BIKE_EN_ROUTE"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_EN_ROUTE",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:00.515+00:00",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "is_active": true,
  "events": [
    {
      "id": 8,
      "case_id": 1,
      "at": "2026-12-22T11:29:00.515+00:00",
      "from_status": "BIKE_ASSIGNED",
      "to_status": "BIKE_EN_ROUTE",
      "actor": "bike:B-JAY-2",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 7 earlier"
  ],
  "...": "64 more fields"
}
```

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "BIKE_ON_SCENE"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_ON_SCENE",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:00.661+00:00",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "is_active": true,
  "events": [
    {
      "id": 9,
      "case_id": 1,
      "at": "2026-12-22T11:29:00.661+00:00",
      "from_status": "BIKE_EN_ROUTE",
      "to_status": "BIKE_ON_SCENE",
      "actor": "bike:B-JAY-2",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 8 earlier"
  ],
  "...": "64 more fields"
}
```

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "AMBULANCE_REQUESTED",
  "note": "Needs transport"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "AMBULANCE_REQUESTED",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.309+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "is_active": true,
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 13,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.309+00:00",
      "from_status": "BIKE_ON_SCENE",
      "to_status": "AMBULANCE_REQUESTED",
      "actor": "bike:B-JAY-2",
      "note": "Needs transport",
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 12 earlier"
  ],
  "...": "62 more fields"
}
```


Moves a field app may make (`backend/app/auth.py`, `FIELD_MOVES`):

| Vehicle | When the case is | You may move it to |
|---|---|---|
| bike | `BIKE_ASSIGNED` | `BIKE_EN_ROUTE`, `TRIAGED` |
| bike | `BIKE_EN_ROUTE` | `BIKE_ON_SCENE` |
| bike | `BIKE_ON_SCENE` | `AMBULANCE_REQUESTED`, `CLOSED_NO_TRANSPORT` |
| ambulance | `AMBULANCE_ASSIGNED` | `AMBULANCE_EN_ROUTE`, `AMBULANCE_REQUESTED` |
| ambulance | `AMBULANCE_EN_ROUTE` | `PATIENT_PICKED_UP` |
| ambulance | `PATIENT_PICKED_UP` | `AT_HOSPITAL` |

#### `POST /api/cases/{case_id}/vitals`

Record one vitals reading for the case you are on. Every field is optional but at least one measurement is needed (`400` otherwise); blood pressure needs both values. `taken_at` is when it was measured (default now, never more than 5 minutes ahead). Units: temperature in °C, glucose in mg/dL, `avpu` one of A, V, P, U.

**Request**
```http
POST /api/cases/1/vitals
Authorization: Bearer <token>
Content-Type: application/json

{
  "pulse": 112,
  "bp_systolic": 90,
  "bp_diastolic": 60,
  "spo2": 91,
  "avpu": "V"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_ON_SCENE",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:00.806+00:00",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "is_active": true,
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 10,
      "case_id": 1,
      "at": "2026-12-22T11:29:00.750+00:00",
      "from_status": "BIKE_ON_SCENE",
      "to_status": "BIKE_ON_SCENE",
      "actor": "bike:B-JAY-2",
      "note": "Patient details updated",
      "kind": "PATIENT",
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 9 earlier"
  ],
  "...": "63 more fields"
}
```

**Request**
```http
POST /api/cases/1/vitals
Authorization: Bearer <token>
Content-Type: application/json

{}
```
**Response** `400`
```json
{
  "detail": "Send at least one measurement"
}
```


#### `POST /api/cases/{case_id}/patient`

Add or change patient details on the case you are on. Only the fields sent change.

**Request**
```http
POST /api/cases/1/patient
Authorization: Bearer <token>
Content-Type: application/json

{
  "name": "Demo Patient",
  "age": 70,
  "sex": "M",
  "conditions": "Demo: hypertension"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_ON_SCENE",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:00.750+00:00",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "is_active": true,
  "events": [
    {
      "id": 10,
      "case_id": 1,
      "at": "2026-12-22T11:29:00.750+00:00",
      "from_status": "BIKE_ON_SCENE",
      "to_status": "BIKE_ON_SCENE",
      "actor": "bike:B-JAY-2",
      "note": "Patient details updated",
      "kind": "PATIENT",
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 9 earlier"
  ],
  "...": "64 more fields"
}
```


#### `POST /api/cases/{case_id}/clinical`

Your on-scene assessment and the specialty the patient needs (`needed_specialty_id`, from the specialty list; `null` clears it). Dispatch uses it to pick the hospital. The assessment is four fields, each up to 1000 characters: `care_condition`, `care_first_aid`, `care_treatment`, `care_notes` (since 28 Dec 2026). Send only the ones that changed; an empty one is cleared. `assessment_note` is then built from them ("Condition: ...", one line per filled field) for whoever reads one text. Sending `assessment_note` itself (up to 1000 characters) still works and clears the four fields; both in one request is `400`.

**Request**
```http
POST /api/cases/1/clinical
Authorization: Bearer <token>
Content-Type: application/json

{
  "assessment_note": "Suspected cardiac event, needs hospital",
  "needed_specialty_id": 2
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "BIKE_ON_SCENE",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:00.892+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "is_active": true,
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 11,
      "case_id": 1,
      "at": "2026-12-22T11:29:00.892+00:00",
      "from_status": "BIKE_ON_SCENE",
      "to_status": "BIKE_ON_SCENE",
      "actor": "bike:B-JAY-2",
      "note": "Needed specialty: Cardiac; Assessment note updated",
      "kind": "CLINICAL",
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 10 earlier"
  ],
  "...": "62 more fields"
}
```


#### `GET /api/cases/{case_id}/chat`

The case's team thread. A responder can read and post only while assigned to the case.

**Request**
```http
GET /api/cases/1/chat
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "messages": [
    {
      "id": 1,
      "case_id": 1,
      "kind": "MESSAGE",
      "sender_actor": "bike:B-JAY-2",
      "sender_name": "B-JAY-2 device (demo)",
      "sender_role": "RESPONDER",
      "text": "On scene, patient conscious, preparing for transfer",
      "call_with": null,
      "call_outcome": null,
      "at": "2026-12-22T11:29:00.948+00:00"
    },
    {
      "id": 2,
      "case_id": 1,
      "kind": "MESSAGE",
      "sender_actor": "dispatcher:asha",
      "sender_name": "Asha, dispatcher (demo)",
      "sender_role": "DISPATCH",
      "text": "Ambulance is being arranged, stay with the patient",
      "call_with": null,
      "call_outcome": null,
      "at": "2026-12-22T11:29:00.984+00:00"
    }
  ],
  "last_read_id": 1,
  "can_post": true
}
```


#### `POST /api/cases/{case_id}/chat`

Post a text message (1 to 1000 characters) to everyone on the case. Text only, no editing or deleting.

**Request**
```http
POST /api/cases/1/chat
Authorization: Bearer <token>
Content-Type: application/json

{
  "text": "On scene, patient conscious, preparing for transfer"
}
```
**Response** `201`
```json
{
  "id": 1,
  "case_id": 1,
  "kind": "MESSAGE",
  "sender_actor": "bike:B-JAY-2",
  "sender_name": "B-JAY-2 device (demo)",
  "sender_role": "RESPONDER",
  "text": "On scene, patient conscious, preparing for transfer",
  "call_with": null,
  "call_outcome": null,
  "at": "2026-12-22T11:29:00.948+00:00"
}
```


#### `POST /api/cases/{case_id}/chat/read`

Mark the thread read up to now (moves your unread marker).

**Request**
```http
POST /api/cases/1/chat/read
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "last_read_id": 2
}
```


#### `GET /api/health`

Open. `{"ok": true}` when the API is up.

**Request**
```http
GET /api/health
```
**Response** `200`
```json
{
  "ok": true
}
```


### 2.4 Errors the rider app must handle

| Code | When you get it | What to do |
|---|---|---|
| `400` | A rule refuses it: an empty vitals reading, a wrong current password, a deactivated vehicle. | Show the `detail`; fix and resend. |
| `401` | Missing, bad or expired token. | Sign in again (refresh earlier to avoid it). |
| `403` | Not your case or your vehicle; a move your role may not make, which is also what you get when dispatch has already moved the case on; a temporary password not yet changed. | Re-read the case with `GET /api/cases` and carry on from its real state. |
| `404` | Unknown case or responder id. | Drop it. |
| `409` | The lifecycle has no such edge from the case's current status (shown below with the hospital portal's example, the one account type that can reach it today). A rider's own moves are checked against its status first, so a rider normally gets `403` instead. | Re-read the case. |
| `422` | A field is missing or out of range. | Fix the request. |
| `429` | Five wrong passwords: the account is locked. | Wait for `Retry-After` seconds. |

Real examples of each, from the same run as everything above:

*400: a vitals reading with no measurement*

**Request**
```http
POST /api/cases/1/vitals
Authorization: Bearer <token>
Content-Type: application/json

{}
```
**Response** `400`
```json
{
  "detail": "Send at least one measurement"
}
```

*401: no token*

**Request**
```http
GET /api/cases
```
**Response** `401`
```json
{
  "detail": "Not authenticated"
}
```

*403: a case this vehicle is not on*

**Request**
```http
POST /api/cases/2/vitals
Authorization: Bearer <token>
Content-Type: application/json

{
  "pulse": 80
}
```
**Response** `403`
```json
{
  "detail": "You can only record vitals for the case you are on"
}
```

*404: unknown case*

**Request**
```http
GET /api/cases/999999
Authorization: Bearer <token>
```
**Response** `404`
```json
{
  "detail": "Case 999999 not found"
}
```

*409: a move the lifecycle does not allow (hospital portal call)*

**Request**
```http
POST /api/cases/2/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "HANDED_OVER"
}
```
**Response** `409`
```json
{
  "detail": "Cannot move case from AMBULANCE_ASSIGNED to HANDED_OVER. Allowed: ['AMBULANCE_EN_ROUTE', 'AMBULANCE_REQUESTED', 'CANCELLED', 'DUPLICATE']"
}
```

*422: a bad coordinate*

**Request**
```http
POST /api/responders/2/location
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": "north",
  "lng": 77.6
}
```
**Response** `422`
```json
{
  "detail": [
    {
      "type": "float_parsing",
      "loc": [
        "body",
        "lat"
      ],
      "msg": "Input should be a valid number, unable to parse string as a number",
      "input": "north"
    }
  ]
}
```

*429: the account is locked*

**Request**
```http
POST /api/auth/login
Content-Type: application/json

{
  "username": "B-EC-2",
  "password": "wrong"
}
```
**Response** `429`
```json
{
  "detail": "Too many failed logins. Account locked; try again in about 5 minutes."
}
```


### 2.5 Live updates

Connect to `wss://<host>/ws?token=<token>`. A responder device receives:

* `case` messages **in full** (the whole case record, including caller, patient, vitals and timeline, because the rider treats the patient) for the case where `bike_id` or `ambulance_id` is its own vehicle;
* `chat` messages for that case.

Nothing else: no other cases, no responders, stats, alerts, hospital beds or configuration. The offer arrives as a `case` message with `status` `BIKE_ASSIGNED`:

```json
{
  "type": "case",
  "case": {
    "id": 1,
    "code": "EMT-261222-0001",
    "status": "BIKE_ASSIGNED",
    "priority": "HIGH",
    "description": "Elderly man collapsed, struggling to breathe",
    "lat": 12.926,
    "lng": 77.585,
    "bike_id": 2,
    "created_at": "2026-12-22T11:28:59.593+00:00",
    "updated_at": "2026-12-22T11:29:00.345+00:00",
    "area": "Jayanagar",
    "bike_code": "B-JAY-2",
    "is_active": true,
    "events": [
      {
        "id": 7,
        "case_id": 1,
        "at": "2026-12-22T11:29:00.345+00:00",
        "from_status": "TRIAGED",
        "to_status": "BIKE_ASSIGNED",
        "actor": "system:escalation",
        "note": "Automatically reassigned after the bike declined",
        "kind": null,
        "ref_case_id": null,
        "ref_case_code": null
      },
      "... 6 earlier"
    ],
    "...": "64 more fields"
  }
}
```

A chat message from dispatch:

```json
{
  "type": "chat",
  "case_id": 1,
  "message": {
    "id": 1,
    "case_id": 1,
    "kind": "MESSAGE",
    "sender_actor": "bike:B-JAY-2",
    "sender_name": "B-JAY-2 device (demo)",
    "sender_role": "RESPONDER",
    "text": "On scene, patient conscious, preparing for transfer",
    "call_with": null,
    "call_outcome": null,
    "at": "2026-12-22T11:29:00.948+00:00"
  },
  "bike_id": 2,
  "ambulance_id": null,
  "hospital_id": null
}
```

Fields: `type`; for `case` the `case` object (the same record `GET /api/cases/{id}` returns; `status`, `bike_id`, `ambulance_id`, `hospital_id`, `lat`/`lng`, `events` and so on); for `chat`: `case_id`, `message` (`id`, `kind` `TEXT` or `CALL`, `sender_actor`, `sender_name`, `sender_role`, `text`, `at`) and the ids `bike_id`, `ambulance_id`, `hospital_id` the server used to route it.
A case a dispatcher takes away from you (a timeout, a reassignment) simply stops arriving; confirm with `GET /api/cases`.
An `sos` message (`sos`: the same object `POST .../sos` returns) arrives whenever your vehicle's SOS is raised, acknowledged by the control room or resolved.
Close codes: **4401** (token missing, bad or expired), **4403** (not allowed: a temporary password has not been changed). Nothing is replayed after a reconnect: call `GET /api/cases` when the feed reopens.

**In the hosted system the feed comes from Supabase Realtime, not `/ws`.** The hosted API runs as serverless functions, which cannot hold a
socket, so it publishes the same messages (same JSON, same filtering) to private Realtime channels. To listen:

1. `GET /api/realtime/token` with your bearer token returns `{"token": "<jwt>", "expires_in": 300, "topics": ["emt:..."]}`. `topics` is the list of channels
   you may join (your own and no others: `emt:responder:<id>` for a responder device, `emt:hospital:<id>` for a hospital, `emt:install:<actor>` for a
   customer install). `403` means this account has no live feed (blocked install, temporary password still to change); `401` means sign in again.
2. Open `wss://<project>.supabase.co/realtime/v1/websocket?apikey=<publishable key>&vsn=1.0.0` and, for each topic, send a `phx_join` on
   `realtime:<topic>` with `config: {"broadcast": {"self": false}, "presence": {"key": ""}, "private": true}` and `access_token: <token>`. A Supabase Realtime
   client library does the same with `realtime.setAuth(<token>)` and `channel(<topic>, {config: {private: true}})`. The publishable key is public by design;
   an app never holds any other Supabase key.
3. Each message arrives as the Broadcast event `emt` whose payload is the message described in this section.
4. Before the token expires (about 4 minutes in) call `GET /api/realtime/token` again and send the new token on each channel as an `access_token` event. A channel
   whose token expires without renewal is closed. Revoking an account (blocking an install, deactivating a user) takes effect within the 5-minute token life.
5. If a join fails (for example right after a brand-new project starts), wait a few seconds and join again with a fresh token. Nothing is replayed after a
   reconnect: reload with `GET /api/cases`.

### 2.6 What the rider app can never see

* Any case it is not assigned to, and the list of all cases, other responders (position, status or phone), stats, alerts, reports, the audit log, master data, users.
* Another vehicle's chat, or a case's chat once it is not assigned to it.
* Configuration rules (SLA targets, timeouts), other hospitals' beds beyond the read-only hospital list.
* Once the bike is released (at patient pickup) it stops receiving that case's live messages, and reading the case or its chat answers `403`. The same holds for an ambulance after handover.

---

## 3. Ambulance app (role `RESPONDER`, vehicle type `AMBULANCE`)

Same account type, same sign-in and token refresh as section 2.1 (the username is the ambulance code, for example `AMB-01`), same live feed as 2.5,
same locations as section 0. The endpoints it may call are exactly the rider app's, listed here; the descriptions and examples are in section 2.3.

**What a crew does not get (decided 23 Dec 2026).** Every answer and live message to an ambulance has the caller's and the patient's identity blanked: `caller_name`, `caller_phone`, `patient_name`, `patient_phone` and `patient_photo` are `null` (also in duplicate links and merged cases), an additional caller's history line reads "Additional caller (name and phone hidden)", and `GET /api/cases/{id}/patient-photo` is `403`. The medical details stay (age, sex, conditions, allergies, vitals, notes) and so does the exact pickup place. No vehicle, bike or ambulance, gets the caller's photos (decided 28 Dec 2026): `caller_photos` is `[]` and `GET /api/cases/{id}/photos/{photo_id}` is `403`. The bike rider on scene briefs the crew. Chat text is not filtered: staff must not type phone numbers there.

| Endpoint | Used for |
|---|---|
| `POST /api/auth/login` | Sign in (section 2.1) |
| `POST /api/auth/otp/request`, `POST /api/auth/otp/verify` | Sign-in by phone code: a DRIVER or PARAMEDIC an admin put on this ambulance (section 3.4) |
| `POST /api/auth/firebase` | The same sign-in when Firebase sends the SMS and checks the code (section 2.1) |
| `POST /api/auth/refresh` | Refresh the token |
| `POST /api/auth/logout` | Sign out: this token stops working at once (section 2.1) |
| `POST /api/me/push-token`, `POST /api/me/push-token/remove` | Push messages about offers on this phone |
| `GET /api/me` | Who this token is; `responder_id` is the ambulance |
| `GET /api/realtime/token` | Token and channels for the hosted live feed (section 2.5) |
| `POST /api/me/password` | Change the password |
| `GET /api/meta` | Status names, the lifecycle and `control_room_phone` |
| `GET /api/health` | Is the API up |
| `POST /api/responders/{responder_id}/location` | Position, every 5 s while en route |
| `POST /api/responders/{responder_id}/location-status` | Location switched off on the phone, no fix, or working again: while on a case, off alerts dispatch |
| `POST /api/responders/{responder_id}/status` | On or off the board; crew signed in by phone only during their shift and after a passed vehicle check |
| `GET /api/crew/me` | The crew member, their ambulance and their open shift (section 3.4) |
| `POST /api/crew/shift/start`, `POST /api/crew/shift/end` | Start and end the shift (section 3.4) |
| `GET /api/crew/checklist/template`, `POST /api/crew/checklist` | The vehicle check (section 3.4) |
| `POST /api/responders/{responder_id}/sos` | The crew is in danger: alerts dispatch at once |
| `GET /api/responders/{responder_id}/sos` | Its SOS history and whether each was acknowledged |
| `POST /api/responders/{responder_id}/sos/{sos_id}/cancel` | The crew is safe: closes its SOS |
| `GET /api/responders/{responder_id}/assignments` | Its mission history: times and how each case ended (see 2.3) |
| `GET /api/me/duty` | Its shift records: when and where it went online and offline (see 2.3) |
| `GET /api/me/attendance` | The signed-in person's attendance and missing details (see 2.3) |
| `GET /api/me/roster` | The signed-in person's planned shifts for the next two weeks (see 2.3) |
| `POST /api/me/photo`, `GET /api/me/photo` | The profile photo (the person's after a phone sign-in, otherwise the account's), which admins see on the dashboard (see 2.3) |
| `POST /api/me/attendance/check-in`, `POST /api/me/attendance/check-out` | Start and end the working day with a photo and position (see 2.3) |
| `GET /api/responders` | Its own record only |
| `GET /api/hospitals` | Destination hospital, beds and specialties (read only) |
| `GET /api/announcements` | The admin's current announcements for the ambulance app |
| `GET /api/cases` | The case it is on |
| `GET /api/cases/{case_id}` | The full case (patient, vitals, assessment, destination hospital) |
| `GET /api/cases/{case_id}/photos/{photo_id}` | A photo the caller added from the app: `403` for a vehicle since 28 Dec 2026 |
| `GET /api/cases/{case_id}/patient-photo` | The patient's photo from the caller's family profile (`404` if none) |
| `POST /api/cases/{case_id}/transition` | Accept, decline, pick up, arrive |
| `POST /api/cases/{case_id}/vitals` | Vitals during transport |
| `POST /api/cases/{case_id}/patient` | Patient details |
| `POST /api/cases/{case_id}/clinical` | Assessment (four fields, or one note) and needed specialty |
| `GET /api/cases/{case_id}/chat` | Read the case thread |
| `POST /api/cases/{case_id}/chat` | Post to the case thread |
| `POST /api/cases/{case_id}/chat/read` | Mark the thread read |

### 3.1 Order of calls through a case

1. **Start of shift:** as 2.2 step 1. A crew member signed in by phone first starts the shift and does the vehicle check (section 3.4).
2. **Offered a case:** a `case` message with `status` `AMBULANCE_ASSIGNED` and `ambulance_id` equal to your `responder_id` (the case carries `hospital_id` and the hospital's name: that is where you are going):

```json
{
  "type": "case",
  "case": {
    "id": 1,
    "code": "EMT-261222-0001",
    "status": "AMBULANCE_ASSIGNED",
    "priority": "HIGH",
    "description": "Elderly man collapsed, struggling to breathe",
    "lat": 12.926,
    "lng": 77.585,
    "bike_id": 2,
    "ambulance_id": 31,
    "hospital_id": 1,
    "created_at": "2026-12-22T11:28:59.593+00:00",
    "updated_at": "2026-12-22T11:29:01.373+00:00",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "area": "Jayanagar",
    "bike_code": "B-JAY-2",
    "ambulance_code": "AMB-01",
    "hospital_name": "Jayanagar General Hospital (demo)",
    "is_active": true,
    "prealert": {
      "id": 1,
      "hospital_id": 1,
      "hospital_name": "Jayanagar General Hospital (demo)",
      "status": "SENT",
      "decline_reason": null,
      "decline_note": null,
      "sent_at": "2026-12-22T11:29:01.373+00:00",
      "sent_by": "dispatcher:asha",
      "responded_at": null,
      "responded_by": null,
      "priority": "HIGH",
      "needed_specialty": "Cardiac",
      "assessment_note": "Suspected cardiac event, needs hospital",
      "ambulance_code": "AMB-01",
      "eta_min": 1.5
    },
    "vitals": [
      {
        "id": 1,
        "case_id": 1,
        "pulse": 112,
        "bp_systolic": 90,
        "bp_diastolic": 60,
        "spo2": 91,
        "resp_rate": null,
        "temperature_c": null,
        "avpu": "V",
        "glucose_mgdl": null,
        "taken_at": "2026-12-22T11:29:00.806+00:00",
        "recorded_at": "2026-12-22T11:29:00.806+00:00",
        "actor": "bike:B-JAY-2"
      }
    ],
    "events": [
      {
        "id": 15,
        "case_id": 1,
        "at": "2026-12-22T11:29:01.373+00:00",
        "from_status": "AMBULANCE_REQUESTED",
        "to_status": "AMBULANCE_REQUESTED",
        "actor": "dispatcher:asha",
        "note": "Pre-alert sent to Jayanagar General Hospital (demo)",
        "kind": "PREALERT_SENT",
        "ref_case_id": null,
        "ref_case_code": null
      },
      "... 14 earlier"
    ],
    "...": "57 more fields"
  }
}
```

3. **Accept or decline:** `{"to": "AMBULANCE_EN_ROUTE"}` accepts; `{"to": "AMBULANCE_REQUESTED"}` declines (the case goes back to dispatch for another ambulance).

*Accept*

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "AMBULANCE_EN_ROUTE"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "AMBULANCE_EN_ROUTE",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.546+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "ambulance_code": "AMB-01",
  "hospital_name": "Jayanagar General Hospital (demo)",
  "is_active": true,
  "prealert": {
    "id": 1,
    "hospital_id": 1,
    "hospital_name": "Jayanagar General Hospital (demo)",
    "status": "SENT",
    "decline_reason": null,
    "decline_note": null,
    "sent_at": "2026-12-22T11:29:01.373+00:00",
    "sent_by": "dispatcher:asha",
    "responded_at": null,
    "responded_by": null,
    "priority": "HIGH",
    "needed_specialty": "Cardiac",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "ambulance_code": "AMB-01",
    "eta_min": 1.5
  },
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 16,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.546+00:00",
      "from_status": "AMBULANCE_ASSIGNED",
      "to_status": "AMBULANCE_EN_ROUTE",
      "actor": "ambulance:AMB-01",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 15 earlier"
  ],
  "...": "57 more fields"
}
```

4. **Locations** every 5 seconds from now on.

*Location*

**Request**
```http
POST /api/responders/31/location
Authorization: Bearer <token>
Content-Type: application/json

{
  "lat": 12.93,
  "lng": 77.59
}
```
**Response** `200`
```json
{
  "id": 31,
  "code": "AMB-01",
  "type": "AMBULANCE",
  "area_id": 1,
  "lat": 12.93,
  "lng": 77.59,
  "status": "BUSY",
  "current_case_id": 1,
  "last_seen": "2026-12-22T11:29:01.594+00:00",
  "registration_no": "KA-00-DEMO-0001",
  "ambulance_level": "ALS",
  "operator": "OWN",
  "partner_id": null,
  "active": 1,
  "crew_name": "Demo crew AMB-01",
  "contact_phone": "080-0000-0000",
  "ownership": "OWNED",
  "rented_from": null,
  "rent_until": null,
  "area": "Jayanagar",
  "case_code": "EMT-261222-0001",
  "partner": null,
  "location_age_sec": 0,
  "stale": false
}
```

5. **Patient on board:** `{"to": "PATIENT_PICKED_UP"}`. Vitals during transport with `POST .../vitals`.

*Pickup*

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "PATIENT_PICKED_UP"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "PATIENT_PICKED_UP",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.619+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "ambulance_code": "AMB-01",
  "hospital_name": "Jayanagar General Hospital (demo)",
  "is_active": true,
  "prealert": {
    "id": 1,
    "hospital_id": 1,
    "hospital_name": "Jayanagar General Hospital (demo)",
    "status": "SENT",
    "decline_reason": null,
    "decline_note": null,
    "sent_at": "2026-12-22T11:29:01.373+00:00",
    "sent_by": "dispatcher:asha",
    "responded_at": null,
    "responded_by": null,
    "priority": "HIGH",
    "needed_specialty": "Cardiac",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "ambulance_code": "AMB-01",
    "eta_min": 2.8
  },
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 17,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.619+00:00",
      "from_status": "AMBULANCE_EN_ROUTE",
      "to_status": "PATIENT_PICKED_UP",
      "actor": "ambulance:AMB-01",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 16 earlier"
  ],
  "...": "57 more fields"
}
```

6. **Arrived at the hospital:** `{"to": "AT_HOSPITAL"}`. The hospital has been sent a pre-alert; it takes the patient over and records the handover (section 4); dispatch closes the case.

*Arrived*

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "AT_HOSPITAL"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "AT_HOSPITAL",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.664+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "ambulance_code": "AMB-01",
  "hospital_name": "Jayanagar General Hospital (demo)",
  "is_active": true,
  "prealert": {
    "id": 1,
    "hospital_id": 1,
    "hospital_name": "Jayanagar General Hospital (demo)",
    "status": "SENT",
    "decline_reason": null,
    "decline_note": null,
    "sent_at": "2026-12-22T11:29:01.373+00:00",
    "sent_by": "dispatcher:asha",
    "responded_at": null,
    "responded_by": null,
    "priority": "HIGH",
    "needed_specialty": "Cardiac",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "ambulance_code": "AMB-01",
    "eta_min": 2.8
  },
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 18,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.664+00:00",
      "from_status": "PATIENT_PICKED_UP",
      "to_status": "AT_HOSPITAL",
      "actor": "ambulance:AMB-01",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 17 earlier"
  ],
  "...": "57 more fields"
}
```

### 3.2 Errors the ambulance app must handle

Exactly those in 2.4. An ambulance may make only the moves in the `ambulance` rows of the table in 2.3; anything else is `403`.

### 3.3 What the ambulance app can never see

Exactly what 2.6 lists, for the case it is on. Its live feed carries the case from the moment it is assigned.

### 3.4 Crew shifts and the vehicle check

An admin adds each crew member on **Admin > Riders** with `crew_role` `DRIVER` or `PARAMEDIC` and puts them on an ambulance (`responder_id`); the ambulance
needs an app login (**Fleet > Create login**). They sign in with their phone (`POST /api/auth/otp/request`, then `/verify`, or `POST /api/auth/firebase`, as in 2.1) and act as the
ambulance. The driver and the paramedic of one ambulance each have their own shift. A sign-in with the ambulance's password is not a person: it has
no shift and is not held by these rules (the simulator signs in that way). Errors here are `409` with a `code`: `NOT_CREW` (a bike rider, a password
sign-in, or a crew member an admin moved since), `SHIFT_CLOSED`, `CHECKLIST_INCOMPLETE`, `VEHICLE_NOT_READY`, `VERSION_CONFLICT`, `ON_TRIP`.
Staff see the shifts live: a `crew_shift` message on the dashboard's feed (not sent to devices).

#### `GET /api/crew/me`

Who is signed in (`crew`: name and `crew_role`), their ambulance (`vehicle`) and their open shift (`shift`, `null` off duty).

**Request**
```http
GET /api/crew/me
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "crew": {
    "id": 2,
    "name": "Demo Driver",
    "crew_role": "DRIVER"
  },
  "vehicle": {
    "id": 36,
    "code": "AMB-06",
    "status": "AVAILABLE",
    "ambulance_level": "BLS",
    "registration_no": "KA-00-DEMO-0006"
  },
  "shift": null
}
```


#### `POST /api/crew/shift/start`

Go on duty in your ambulance, with the odometer reading if the app has it. Pressing it again answers `200` with the same open shift. A crew member moved to another ambulance since gets a new shift there; the old one ends.

**Request**
```http
POST /api/crew/shift/start
Authorization: Bearer <token>
Content-Type: application/json

{
  "odometer_km": 48210
}
```
**Response** `201`
```json
{
  "id": 1,
  "rider_id": 2,
  "responder_id": 36,
  "started_at": "2026-12-22T11:29:05.577+00:00",
  "odometer_start_km": 48210,
  "ended_at": null,
  "odometer_end_km": null,
  "ended_by": null,
  "end_reason": null,
  "end_note": null,
  "crew_name": "Demo Driver",
  "crew_role": "DRIVER",
  "responder_code": "AMB-06",
  "open": true,
  "checklist": null
}
```


#### `GET /api/crew/checklist/template`

The vehicle check for this ambulance: each item's `key`, `label`, `group`, whether it is `required`, its `input` (`check`, `percent`, `number`) and `min_acceptable`. An ALS ambulance also checks its ventilator. `version` goes up when the list changes.

**Request**
```http
GET /api/crew/checklist/template
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": "tpl-bls",
  "version": 1,
  "items": [
    {
      "key": "tyres",
      "label": "Tyres and brakes",
      "group": "vehicle",
      "required": true,
      "input": "check",
      "min_acceptable": null
    },
    {
      "key": "siren",
      "label": "Siren and beacon",
      "group": "vehicle",
      "required": true,
      "input": "check",
      "min_acceptable": null
    },
    "... 8 more"
  ]
}
```


#### `POST /api/crew/checklist`

Send the answers (`status` `ok`, `notOk` or `notApplicable`; `value` for levels; `note`). Every required item needs an answer (`400` names the missing ones); an old `template_version` is `409 VERSION_CONFLICT`. The server decides `readiness`: a required item not OK or under its minimum makes it `NOT_READY`, an optional item not OK `READY_WITH_WARNINGS`; `problems` lists the items. A `NOT_READY` check takes an available ambulance off the board. Repeat the check after fixing something.

**Request**
```http
POST /api/crew/checklist
Authorization: Bearer <token>
Content-Type: application/json

{
  "shift_id": 1,
  "template_version": 1,
  "items": [
    {
      "key": "tyres",
      "status": "ok",
      "value": null
    },
    {
      "key": "siren",
      "status": "ok",
      "value": null
    },
    {
      "key": "fuel",
      "status": "ok",
      "value": 80
    },
    {
      "key": "ac",
      "status": "ok",
      "value": null
    },
    {
      "key": "oxygen",
      "status": "ok",
      "value": 30
    },
    {
      "key": "stretcher",
      "status": "ok",
      "value": null
    },
    {
      "key": "aed",
      "status": "ok",
      "value": null
    },
    {
      "key": "firstAid",
      "status": "ok",
      "value": null
    },
    {
      "key": "extinguisher",
      "status": "ok",
      "value": null
    },
    {
      "key": "ppe",
      "status": "ok",
      "value": null
    }
  ]
}
```
**Response** `201`
```json
{
  "id": 1,
  "shift_id": 1,
  "responder_id": 36,
  "rider_id": 2,
  "template_version": 1,
  "items": [
    {
      "key": "tyres",
      "status": "ok",
      "value": null,
      "note": null
    },
    {
      "key": "siren",
      "status": "ok",
      "value": null,
      "note": null
    },
    "... 8 more"
  ],
  "readiness": "NOT_READY",
  "problems": [
    "oxygen"
  ],
  "submitted_at": "2026-12-22T11:29:05.642+00:00"
}
```

**Request**
```http
POST /api/crew/checklist
Authorization: Bearer <token>
Content-Type: application/json

{
  "shift_id": 1,
  "template_version": 1,
  "items": [
    {
      "key": "tyres",
      "status": "ok",
      "value": null
    },
    {
      "key": "siren",
      "status": "ok",
      "value": null
    },
    {
      "key": "fuel",
      "status": "ok",
      "value": 80
    },
    {
      "key": "ac",
      "status": "notOk",
      "value": null,
      "note": "Not cooling"
    },
    {
      "key": "oxygen",
      "status": "ok",
      "value": 80
    },
    {
      "key": "stretcher",
      "status": "ok",
      "value": null
    },
    {
      "key": "aed",
      "status": "ok",
      "value": null
    },
    {
      "key": "firstAid",
      "status": "ok",
      "value": null
    },
    {
      "key": "extinguisher",
      "status": "ok",
      "value": null
    },
    {
      "key": "ppe",
      "status": "ok",
      "value": null
    }
  ]
}
```
**Response** `201`
```json
{
  "id": 2,
  "shift_id": 1,
  "responder_id": 36,
  "rider_id": 2,
  "template_version": 1,
  "items": [
    {
      "key": "tyres",
      "status": "ok",
      "value": null,
      "note": null
    },
    {
      "key": "siren",
      "status": "ok",
      "value": null,
      "note": null
    },
    "... 8 more"
  ],
  "readiness": "READY_WITH_WARNINGS",
  "problems": [
    "ac"
  ],
  "submitted_at": "2026-12-22T11:29:05.704+00:00"
}
```


#### `POST /api/responders/{responder_id}/status`

For crew signed in by phone, `AVAILABLE` needs an open shift and a latest check that is not `NOT_READY`:

**Request**
```http
POST /api/responders/36/status
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "AVAILABLE"
}
```
**Response** `409`
```json
{
  "detail": "Start your shift first",
  "code": "SHIFT_CLOSED"
}
```

**Request**
```http
POST /api/responders/36/status
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "AVAILABLE"
}
```
**Response** `409`
```json
{
  "detail": "The vehicle check did not pass: oxygen",
  "code": "VEHICLE_NOT_READY"
}
```

**Request**
```http
POST /api/responders/36/status
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "AVAILABLE"
}
```
**Response** `200`
```json
{
  "id": 36,
  "code": "AMB-06",
  "type": "AMBULANCE",
  "area_id": 8,
  "lat": 12.999631794123037,
  "lng": 77.56961491657202,
  "status": "AVAILABLE",
  "current_case_id": null,
  "last_seen": "2026-12-22T11:28:59.289+00:00",
  "registration_no": "KA-00-DEMO-0006",
  "ambulance_level": "BLS",
  "operator": "OWN",
  "partner_id": null,
  "active": 1,
  "crew_name": "Demo crew AMB-06",
  "contact_phone": "080-0000-0000",
  "ownership": "OWNED",
  "rented_from": null,
  "rent_until": null,
  "area": "Malleshwaram",
  "case_code": null,
  "partner": null,
  "location_age_sec": 6,
  "stale": false
}
```


#### `POST /api/crew/shift/end`

Go off duty. `note` is required: a few words about the shift (`409 NOTE_NEEDED` without it); send `lat`, `lng` and `accuracy_m` too when the phone has a position. When nobody of the ambulance's crew is left on duty it goes `OFFLINE` and its shift record ends with this note and position. Refused during a trip (`409 ON_TRIP`): finish the trip first.

**Request**
```http
POST /api/crew/shift/end
Authorization: Bearer <token>
Content-Type: application/json

{
  "odometer_km": 48262,
  "note": "Oxygen refilled at base",
  "lat": 12.9301,
  "lng": 77.5812
}
```
**Response** `200`
```json
{
  "id": 1,
  "rider_id": 2,
  "responder_id": 36,
  "started_at": "2026-12-22T11:29:05.577+00:00",
  "odometer_start_km": 48210,
  "ended_at": "2026-12-22T11:29:05.836+00:00",
  "odometer_end_km": 48262,
  "ended_by": "ambulance:AMB-06",
  "end_reason": "ENDED_BY_CREW",
  "end_note": "Oxygen refilled at base",
  "crew_name": "Demo Driver",
  "crew_role": "DRIVER",
  "responder_code": "AMB-06",
  "open": false,
  "checklist": {
    "id": 2,
    "readiness": "READY_WITH_WARNINGS",
    "problems": [
      "ac"
    ],
    "submitted_at": "2026-12-22T11:29:05.704+00:00",
    "template_version": 1
  }
}
```


#### `GET /api/crew/shifts`

For the dashboard (dispatch, operations, auditors), not the app: shifts newest first, each with its latest check (`?open_only=true`, `?responder_id=`). `GET /api/crew/checklists/{checklist_id}` gives one check's answers.

**Request**
```http
GET /api/crew/shifts?open_only=true
Authorization: Bearer <token>
```
**Response** `200`
```json
[
  {
    "id": 1,
    "rider_id": 2,
    "responder_id": 36,
    "started_at": "2026-12-22T11:29:05.577+00:00",
    "odometer_start_km": 48210,
    "ended_at": null,
    "odometer_end_km": null,
    "ended_by": null,
    "end_reason": null,
    "end_note": null,
    "crew_name": "Demo Driver",
    "crew_role": "DRIVER",
    "responder_code": "AMB-06",
    "open": true,
    "checklist": {
      "id": 2,
      "readiness": "READY_WITH_WARNINGS",
      "problems": [
        "ac"
      ],
      "submitted_at": "2026-12-22T11:29:05.704+00:00",
      "template_version": 1
    }
  }
]
```

**Request**
```http
GET /api/crew/checklists/2
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 2,
  "shift_id": 1,
  "responder_id": 36,
  "rider_id": 2,
  "template_version": 1,
  "items": [
    {
      "key": "tyres",
      "status": "ok",
      "value": null,
      "note": null
    },
    {
      "key": "siren",
      "status": "ok",
      "value": null,
      "note": null
    },
    "... 8 more"
  ],
  "readiness": "READY_WITH_WARNINGS",
  "problems": [
    "ac"
  ],
  "submitted_at": "2026-12-22T11:29:05.704+00:00"
}
```



---

## 4. Hospital portal (reference; not one of the three apps)

A hospital account (`hosp-<id>` in the demo) is bound to one hospital. It reads only cases going to its hospital and answers pre-alerts. These are its endpoints; the three
apps above never call them.

| Endpoint | Used for |
|---|---|
| `POST /api/auth/login`, `POST /api/auth/refresh`, `POST /api/auth/logout`, `GET /api/me`, `POST /api/me/password`, `GET /api/meta`, `GET /api/health` | As for the other apps |
| `GET /api/cases` | The cases routed to this hospital |
| `GET /api/realtime/token` | Token and channels for the hosted live feed (its channel is `emt:hospital:<id>`; steps in section 2.5) |
| `GET /api/cases/{case_id}` | One such case, in full (it receives the patient) |
| `GET /api/cases/{case_id}/photos/{photo_id}` | A photo the caller added from the app: `403` for a vehicle since 28 Dec 2026 |
| `GET /api/cases/{case_id}/patient-photo` | The patient's photo from the caller's family profile (`404` if none) |
| `POST /api/cases/{case_id}/prealert/accept` | Accept the pre-alert (the ambulance is on its way) |
| `POST /api/cases/{case_id}/prealert/decline` | Decline it (`reason`: `NO_BEDS`, `NO_SPECIALIST` or `OTHER`); dispatch picks another hospital |
| `POST /api/cases/{case_id}/transition` | Only `HANDED_OVER`, only for its own cases |
| `POST /api/cases/{case_id}/treatment` | Treatment updates after handover (`UNDER_TREATMENT`, `ADMITTED`, `ICU`, `REFERRED`, `DISCHARGED`) |
| `POST /api/hospitals/{hospital_id}/beds` | The current number of free beds |
| `GET /api/cases/{case_id}/chat`, `POST /api/cases/{case_id}/chat`, `POST /api/cases/{case_id}/chat/read` | The case thread, while the case is going to this hospital |

*Accept a pre-alert*

**Request**
```http
POST /api/cases/1/prealert/accept
Authorization: Bearer <token>
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "AT_HOSPITAL",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.707+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "ambulance_code": "AMB-01",
  "hospital_name": "Jayanagar General Hospital (demo)",
  "is_active": true,
  "prealert": {
    "id": 1,
    "hospital_id": 1,
    "hospital_name": "Jayanagar General Hospital (demo)",
    "status": "ACCEPTED",
    "decline_reason": null,
    "decline_note": null,
    "sent_at": "2026-12-22T11:29:01.373+00:00",
    "sent_by": "dispatcher:asha",
    "responded_at": "2026-12-22T11:29:01.707+00:00",
    "responded_by": "hospital:hosp-1",
    "priority": "HIGH",
    "needed_specialty": "Cardiac",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "ambulance_code": "AMB-01",
    "eta_min": 2.8
  },
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 19,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.707+00:00",
      "from_status": "AT_HOSPITAL",
      "to_status": "AT_HOSPITAL",
      "actor": "hospital:hosp-1",
      "note": "Jayanagar General Hospital (demo) accepted the pre-alert",
      "kind": "PREALERT_ACCEPTED",
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 18 earlier"
  ],
  "...": "57 more fields"
}
```

*Hand over*

**Request**
```http
POST /api/cases/1/transition
Authorization: Bearer <token>
Content-Type: application/json

{
  "to": "HANDED_OVER"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "HANDED_OVER",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.766+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "ambulance_code": "AMB-01",
  "hospital_name": "Jayanagar General Hospital (demo)",
  "is_active": true,
  "prealert": {
    "id": 1,
    "hospital_id": 1,
    "hospital_name": "Jayanagar General Hospital (demo)",
    "status": "ACCEPTED",
    "decline_reason": null,
    "decline_note": null,
    "sent_at": "2026-12-22T11:29:01.373+00:00",
    "sent_by": "dispatcher:asha",
    "responded_at": "2026-12-22T11:29:01.707+00:00",
    "responded_by": "hospital:hosp-1",
    "priority": "HIGH",
    "needed_specialty": "Cardiac",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "ambulance_code": "AMB-01",
    "eta_min": 2.8
  },
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 20,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.766+00:00",
      "from_status": "AT_HOSPITAL",
      "to_status": "HANDED_OVER",
      "actor": "hospital:hosp-1",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 19 earlier"
  ],
  "...": "57 more fields"
}
```

*A treatment update*

**Request**
```http
POST /api/cases/1/treatment
Authorization: Bearer <token>
Content-Type: application/json

{
  "status": "ADMITTED",
  "text": "Admitted to cardiac care"
}
```
**Response** `200`
```json
{
  "id": 1,
  "code": "EMT-261222-0001",
  "status": "HANDED_OVER",
  "priority": "HIGH",
  "description": "Elderly man collapsed, struggling to breathe",
  "lat": 12.926,
  "lng": 77.585,
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1,
  "created_at": "2026-12-22T11:28:59.593+00:00",
  "updated_at": "2026-12-22T11:29:01.808+00:00",
  "assessment_note": "Suspected cardiac event, needs hospital",
  "area": "Jayanagar",
  "bike_code": "B-JAY-2",
  "ambulance_code": "AMB-01",
  "hospital_name": "Jayanagar General Hospital (demo)",
  "is_active": true,
  "prealert": {
    "id": 1,
    "hospital_id": 1,
    "hospital_name": "Jayanagar General Hospital (demo)",
    "status": "ACCEPTED",
    "decline_reason": null,
    "decline_note": null,
    "sent_at": "2026-12-22T11:29:01.373+00:00",
    "sent_by": "dispatcher:asha",
    "responded_at": "2026-12-22T11:29:01.707+00:00",
    "responded_by": "hospital:hosp-1",
    "priority": "HIGH",
    "needed_specialty": "Cardiac",
    "assessment_note": "Suspected cardiac event, needs hospital",
    "ambulance_code": "AMB-01",
    "eta_min": 2.8
  },
  "treatment_updates": [
    {
      "id": 1,
      "hospital_id": 1,
      "hospital_name": "Jayanagar General Hospital (demo)",
      "status": "ADMITTED",
      "text": "Admitted to cardiac care",
      "actor": "hospital:hosp-1",
      "at": "2026-12-22T11:29:01.808+00:00"
    }
  ],
  "vitals": [
    {
      "id": 1,
      "case_id": 1,
      "pulse": 112,
      "bp_systolic": 90,
      "bp_diastolic": 60,
      "spo2": 91,
      "resp_rate": null,
      "temperature_c": null,
      "avpu": "V",
      "glucose_mgdl": null,
      "taken_at": "2026-12-22T11:29:00.806+00:00",
      "recorded_at": "2026-12-22T11:29:00.806+00:00",
      "actor": "bike:B-JAY-2"
    }
  ],
  "events": [
    {
      "id": 20,
      "case_id": 1,
      "at": "2026-12-22T11:29:01.766+00:00",
      "from_status": "AT_HOSPITAL",
      "to_status": "HANDED_OVER",
      "actor": "hospital:hosp-1",
      "note": null,
      "kind": null,
      "ref_case_id": null,
      "ref_case_code": null
    },
    "... 19 earlier"
  ],
  "...": "56 more fields"
}
```

*Update free beds*

**Request**
```http
POST /api/hospitals/1/beds
Authorization: Bearer <token>
Content-Type: application/json

{
  "beds_available": 6
}
```
**Response** `200`
```json
{
  "id": 1,
  "name": "Jayanagar General Hospital (demo)",
  "area_id": 1,
  "lat": 12.9298,
  "lng": 77.5801,
  "beds_available": 6,
  "beds_updated_at": "2026-12-22T11:29:02.029+00:00",
  "phone": "080-0000-0000",
  "partner": 0,
  "active": 1,
  "area": "Jayanagar",
  "specialty_list": [
    {
      "id": 2,
      "name": "Cardiac"
    },
    {
      "id": 3,
      "name": "General"
    },
    "... 1 more"
  ],
  "specialty_ids": [
    2,
    3,
    "... 1 more"
  ],
  "specialties": "Cardiac,General,Trauma",
  "bed_age_min": 0.0,
  "beds_stale": false,
  "bed_stale_after_min": 120.0
}
```


Its live feed carries only `chat` messages for cases going to it:

```json
{
  "type": "chat",
  "case_id": 1,
  "message": {
    "id": 3,
    "case_id": 1,
    "kind": "MESSAGE",
    "sender_actor": "dispatcher:asha",
    "sender_name": "Asha, dispatcher (demo)",
    "sender_role": "DISPATCH",
    "text": "Ambulance AMB-01 is on its way to you with a cardiac patient",
    "call_with": null,
    "call_outcome": null,
    "at": "2026-12-22T11:29:01.449+00:00"
  },
  "bike_id": 2,
  "ambulance_id": 31,
  "hospital_id": 1
}
```

---

## 5. Where the data goes

Everything an app sends is a row in the case's audit trail under the app's own account (`user-app:install-xxxxxxxx`, `bike:B-JAY-2`, `ambulance:AMB-01`, `hospital:hosp-1`), so the dashboard can show who did what and when,
and the reports (turnaround per stage, SLA, resource use, hospitals, outcomes and feedback) are built from those rows. The recorded run above was case `1` of this demo database.
