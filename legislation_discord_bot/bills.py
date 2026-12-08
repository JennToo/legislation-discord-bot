import asyncio
import pathlib
import json
import logging
from copy import deepcopy

import aiohttp
import arrow

SESSION_YEAR = "2026"
SESSION_TYPE = "2026 Regular Session"
INTRODUCED_BILL_LINK_TEMPLATE = "https://alaleg.gov/legislation/{}-2026RS"
MEETING_LINK_TEMPLATE = "https://alaleg.gov/schedule/{}"
CONFIG = pathlib.Path("./config.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:162.0) Gecko/20100101 Firefox/162.0",
    "Accept": "application/graphql-response+json, application/graphql+json, application/json, text/event-stream, multipart/mixed",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://alaleg.gov/schedule/meetings",
    "x-requested-with": "XMLHttpRequest",
    "content-type": "application/json",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}


async def graphql(session, query):
    async with session.post(
        "https://alaleg.gov/graphql", json=query, headers=HEADERS
    ) as result:
        result.raise_for_status()
        result_json = await result.json()
    return result_json


async def get_meetings(session):
    result_json = await graphql(session, BASE_QUERY_MEETING)
    return result_json["data"]["meetings"]["data"]


# Hey bro why are you async tho
async def get_meetings_by_bill(all_meetings, config):
    meetings = {}
    for meeting_detail in all_meetings:
        for agenda_item in meeting_detail["agendaItems"]:
            if agenda_item["instrumentNbr"] in config["bills-of-interest"]:
                data = deepcopy(agenda_item)
                for field in AGENDA_ITEM_COPY_ITEMS:
                    data[field] = meeting_detail[field]
                meetings[agenda_item["instrumentNbr"]] = data
    return meetings


async def get_bills(session):
    bills = {}
    offset = 0
    while True:
        query = deepcopy(BASE_QUERY)
        query["variables"]["limit"] = PAGE_SIZE
        query["variables"]["offset"] = offset

        result_json = await graphql(session, query)

        for bill in result_json["data"]["instruments"]["data"]:
            bills[bill["instrumentNbr"]] = bill

        offset += len(result_json["data"]["instruments"]["data"])
        print(f"Got bills up to {offset}")
        if (
            offset > result_json["data"]["instruments"]["count"]
            or len(result_json["data"]["instruments"]["data"]) < PAGE_SIZE
            or True
        ):
            break
        await asyncio.sleep(SCRAPE_PAGE_INTERVAL)

    return bills


def render_new_bill(bill, config):
    message = render_new_obj(
        bill, "Bill", RELEVANT_BILL_FIELDS, bill["instrumentNbr"], config
    )
    message.append(
        "[Link to Bill Info]("
        + INTRODUCED_BILL_LINK_TEMPLATE.format(bill["instrumentNbr"])
        + ")"
    )
    return "\n".join(message)


def render_new_meeting(meeting, config):
    message = render_new_obj(
        meeting, "Meeting", RELEVANT_MEETING_FIELDS, meeting["instrumentNbr"], config
    )
    return "\n".join(message)


def render_new_obj(obj, name, fields, id_, config):
    message = [f"# New {name}"]
    if id_ in config["bills-of-interest"]:
        message = [f"# \u26a0 New {name} for Bill of Interest \u26a0"]
    for field, display_name in fields.items():
        value = obj.get(field, "UNKNOWN")
        if field == "startDate":
            value = discord_date(value)
        if field == "sponsor":
            value = value["lastNameFirstInitial"]
            if "Montgomery" in value:
                value += " :sparkles:"
        message.append(f" - **{display_name}**: {value}")
    return message


def maybe_render_changed_bill(old_bill, new_bill, config):
    return maybe_render_changed_obj(
        old_bill,
        new_bill,
        "Bill",
        RELEVANT_BILL_FIELDS,
        old_bill["instrumentNbr"],
        config,
    )


def maybe_render_changed_meeting(old_meeting, new_meeting, config):
    return maybe_render_changed_obj(
        old_meeting,
        new_meeting,
        "Meeting",
        RELEVANT_MEETING_FIELDS,
        old_meeting["instrumentNbr"],
        config,
    )


def maybe_render_changed_obj(old_obj, new_obj, name, fields, id_, config):
    message = [f"## Changed {name}"]
    if id_ in config["bills-of-interest"]:
        message = [f"# \u26a0 Changed {name} of Interest \u26a0"]
    message.append(f" - **Bill**: {id_} - {new_obj.get('shortTitle')}")

    found_change = False
    for field, display_name in fields.items():
        old_value = old_obj[field]
        new_value = new_obj[field]
        if old_value != new_value:
            if field == "startDate":
                old_value = discord_date(old_value)
                new_value = discord_date(new_value)
            message.append(f" - **Previous {display_name}**: {old_value}")
            message.append(f" - **New {display_name}**: {new_value}")
            found_change = True

    return found_change, "\n".join(message)


def render_all_bills(old_bills, new_bills, config):
    result = []
    for bill_number in new_bills:
        if bill_number not in old_bills:
            result.append(render_new_bill(new_bills[bill_number], config))
        else:
            changed, rendering = maybe_render_changed_bill(
                old_bills[bill_number], new_bills[bill_number], config
            )
            if changed:
                result.append(rendering)
    return result


def render_all_meetings(old_meetings, new_meetings, config):
    result = []
    for bill_number in new_meetings:
        if bill_number not in old_meetings:
            result.append(render_new_meeting(new_meetings[bill_number], config))
        else:
            changed, rendering = maybe_render_changed_meeting(
                old_meetings[bill_number], new_meetings[bill_number], config
            )
            if changed:
                result.append(rendering)
    return result


def render_bills_summary(bills, config):
    result = "## Status\n"
    for bill_id in config["bills-of-interest"]:
        bill = bills[bill_id]
        result += f"**{bill_id}**: ({bill['sponsor']}) {bill['shortTitle'][:40]}\n"
        result += f"- S:{bill['currentStatus']}\n"
        result += f"- Com:{bill['assignedCommittee']}\n"
        result += "\n"
    result = (
        result.replace("House of Origin", "HoO")
        .replace("Second", "2nd")
        .replace("Committee", "Com")
        .replace("(House)", "(H)")
        .replace("(Senate)", "(S)")
    )
    return result


def render_meetings_summary(meetings, config):
    result = "## Meetings\n"
    found_any = False
    for bill_id in config["bills-of-interest"]:
        if bill_id not in meetings:
            continue
        found_any = True
        meeting = meetings[bill_id]
        result += (
            f"**{bill_id}**: ({meeting['sponsor']}) {meeting['shortTitle'][:50]}\n"
        )
        result += f"- **C:** {meeting['committee']}\n"
        result += f"- **Loc:** {meeting['location']}\n"
        result += f"- **Time:** {discord_date(meeting['startDate'])}\n"
        result += f"- **PubHear:** {meeting['hasPublicHearing']}\n"
        result += "\n"
    if not found_any:
        result += "No meetings for relevant bills found\n"
    return result


def discord_date(iso_str):
    try:
        return f"<t:{int(arrow.get(iso_str).timestamp())}>"
    except arrow.parser.ParserError:
        return iso_str


def load_bill_database():
    return json.loads(BILL_DATABASE_FILE.read_text())


def save_bill_database(bills):
    BILL_DATABASE_FILE.write_text(json.dumps(bills, indent=4))


def load_meeting_database():
    return json.loads(MEETING_DATABASE_FILE.read_text())


def save_meeting_database(meetings):
    MEETING_DATABASE_FILE.write_text(json.dumps(meetings, indent=4))


def load_config():
    return json.loads(CONFIG.read_text())


def save_config(config):
    return CONFIG.write_text(json.dumps(config, indent=4))


def dump_all():
    async def run():
        async with aiohttp.ClientSession() as session:
            config = load_config()
            old_bills = load_bill_database()

            print("Scraping bills")
            new_bills = await get_bills(session)
            old_meetings = load_meeting_database()
            print("Scraping meetings")
            new_meetings = await get_meetings(session)

            for server in config["servers"]:
                if not server["enabled"]:
                    continue
                old_server_meetings = old_meetings.get(server["server_id"], {})
                new_server_meetings = await get_meetings_by_bill(new_meetings, server)
                for message in render_all_meetings(
                    old_server_meetings, new_server_meetings, server
                ) + render_all_bills(old_bills, new_bills, server):
                    print(
                        f"New message for server %s: %s"
                        % (server["server_name"], message)
                    )
                old_meetings[server["server_id"]] = new_server_meetings

    asyncio.run(run())


BILL_DATABASE_FILE = pathlib.Path("bill-database.json")
MEETING_DATABASE_FILE = pathlib.Path("meeting-database.json")
PAGE_SIZE = 15
SCRAPE_PAGE_INTERVAL = 5
RELEVANT_BILL_FIELDS = {
    "instrumentNbr": "Bill",
    "sponsor": "Sponsor",
    "assignedCommittee": "Committee",
    "prefiledDate": "Prefiled Date",
    "firstReadDate": "First Read",
    "currentStatus": "Status",
    "subject": "Subject",
    "shortTitle": "Title",
}
AGENDA_ITEM_COPY_ITEMS = {"committee", "body", "title", "location", "startDate"}
RELEVANT_MEETING_FIELDS = {
    "instrumentNbr": "Bill",
    "shortTitle": "Title",
    "sponsor": "Sponsor",
    "committee": "Committee",
    "body": "Body",
    "hasPublicHearing": "Public Hearing Requested",
    "title": "Meeting",
    "location": "Location",
    "startDate": "Date",
}
BASE_QUERY = {
    "operationName": "legislationSearch",
    "query": """query legislationSearch($personalCategories: PersonalCategories, $query: String, $type: InstrumentType, $order: Order = [
"sessionAbbreviation", 
"DESC"], $offset: Int, $limit: Int, $where: InstrumentWhere! = {}, $search: String, $showSnippets: Boolean!) {
  instruments(
    personalCategories: $personalCategories
    fullTextQuery: $query
    where: [{instrumentType: {eq: $type}}, $where]
    order: $order
    limit: $limit
    offset: $offset
    search: $search
  ) {
    data {
      instrumentNbr
      instrumentType
      sessionAbbreviation
      body
      subject
      shortTitle
      currentStatus
      passedHouse
      passedSenate
      isLocalLegislation
      isConstitutionalAmendment
      textContent(excerptMatching: $query, onlyReturnMatch: true) @include(if: $showSnippets)
      assignedCommittee
      allCommittees
      prefiledDate
      firstReadDate
      secondReadDate
      lastAction
      lastActionDate
      actNbr
      actSummary
      viewEnacted
      effectiveDateCertain
      effectiveDateOther
      companionInstrumentNbr
      nomineeName
      boardOrCommission
      introducedDate
      confirmedDate
      apptAuthority
      session {
        name
        __typename
      }
      sponsor {
        lastNameFirstInitial
        honorificFullName
        body
        displayId
        __typename
      }
      companion {
        sponsor {
          lastNameFirstInitial
          __typename
        }
        __typename
      }
      cosponsors {
        lastNameFirstInitial
        displayId
        body
        __typename
      }
      __typename
    }
    count
    __typename
  }
}""",
    "variables": {
        "limit": 15,
        "offset": 15,
        "query": None,
        "showSnippets": False,
        "type": "B",
        "where": {"sessionName": {"in": [SESSION_TYPE]}},
    },
}
BASE_QUERY_MEETING = {
    "operationName": "meetings",
    "query": """query meetings($body: OrganizationBody, $syncedWithLinx: Boolean, $autoScroll: Boolean!, $locationName: String) {
  meetings(
    where: {body: {eq: $body}, startDate: {gteToday: true}, syncedWithLinx: {eq: $syncedWithLinx}, status: {or: [{eq: Released}, {eq: null}]}, locationName: {eq: $locationName}}
  ) {
    data {
      id
      startDate
      startTime
      locationName
      title
      description
      contactName
      contactInfo
      body
      hasPublicHearing
      hasLivestream
      committeeName
      agendaUrl
      sessionAbbreviation
      ...meetingCard_Meeting
      agendaItems @skip(if: $autoScroll) {
        id
        instrumentNbr
        shortTitle
        hasPublicHearing
        sponsor {
          lastNameFirstInitial
          __typename
        }
        __typename
      }
      __typename
    }
    count
    __typename
  }
}
fragment meetingCard_Meeting on Meeting {
  startDate
  startTime
  title
  description
  contactName
  contactInfo
  locationName
  committeeName
  hasLivestream
  hasPublicHearing
  __typename
}""",
    "variables": {"autoScroll": False},
}

if __name__ == "__main__":
    dump_all()
