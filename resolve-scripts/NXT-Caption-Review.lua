--[[  NXT Caption Review
  Human-in-the-loop review of the caption spots an LLM was unsure about.
  Reads   ~/Documents/resolve-captions/review_spots.lua   (written by the agent)
  Writes  ~/Documents/resolve-captions/review_decisions.json
  Per spot: hear it (jumps the Resolve playhead), then keep / accept LLM / manual.
  Run from Resolve: Workspace -> Scripts -> NXT-Caption-Review.
--]]

local HOME    = os.getenv("HOME")
local DIR     = HOME .. "/Documents/resolve-captions"
local SPOTS   = DIR .. "/review_spots.lua"
local OUTFILE = DIR .. "/review_decisions.json"

-- ---------- load spots ------------------------------------------------------
local ok, spots = pcall(dofile, SPOTS)
if not ok or type(spots) ~= "table" then
    print("[NXT Review] could not load " .. SPOTS .. " (" .. tostring(spots) .. ")")
    return
end
if #spots == 0 then
    print("[NXT Review] no uncertain spots to review — nothing to do.")
    return
end

-- ---------- Resolve handles -------------------------------------------------
local resolve = resolve or (bmd and bmd.scriptapp and bmd.scriptapp("Resolve"))
local proj = resolve:GetProjectManager():GetCurrentProject()
local tl   = proj:GetCurrentTimeline()

local function frame_to_tc(frame, fps)
    fps = math.floor((fps or 25) + 0.5)
    local f = frame % fps
    local totalSec = math.floor(frame / fps)
    local s = totalSec % 60
    local m = math.floor(totalSec / 60) % 60
    local h = math.floor(totalSec / 3600)
    return string.format("%02d:%02d:%02d:%02d", h, m, s, f)
end

-- ---------- UI --------------------------------------------------------------
-- resolve/bmd are injected in Utility scripts; fu/fusion may not be — resolve it
local fusion = fu or fusion or (resolve and resolve.Fusion and resolve:Fusion())
if not fusion then print("[NXT Review] Fusion UI not available in this context.") return end
local ui   = fusion.UIManager
local disp = bmd.UIDispatcher(ui)

local KEEP, LLM, MANUAL = 0, 1, 2

-- one row per spot (compact: 3 lines)
local rows = {}
for i, s in ipairs(spots) do
    local rid = tostring(i)
    rows[#rows + 1] = ui:VGroup{ Weight = 0,
        ui:HGroup{ Weight = 0,
            ui:Label{ Text = "[" .. frame_to_tc(s.start_frame, s.fps) .. "]  " .. (s.reason or ""),
                      Weight = 1, StyleSheet = "color: #9aa0a6; font-size: 11px;" },
            ui:Button{ ID = "play" .. rid, Text = "> Play", Weight = 0 },
        },
        ui:Label{ Text = "orig: " .. tostring(s.original or "") ..
                         "        LLM: " .. tostring(s.suggestion or ""),
                  Weight = 0, StyleSheet = "color: #e8eaed;" },
        ui:HGroup{ Weight = 0,
            ui:ComboBox{ ID = "mode" .. rid, Weight = 0 },
            ui:LineEdit{ ID = "manual" .. rid, Text = tostring(s.suggestion or s.original or ""),
                         Weight = 1, PlaceholderText = "manual text" },
        },
        ui:VGap(10),
    }
end

-- fixed top bar with the buttons (always visible), scrollable content below
local win = disp:AddWindow({
    ID = "NXTReview",
    WindowTitle = "NXT Caption Review  -  " .. #spots .. " uncertain spots",
    Geometry = { 180, 90, 800, 880 },
},
    ui:VGroup{
        ui:HGroup{ Weight = 0,
            ui:Label{ Text = "Uncertain captions. Listen, then decide.",
                      Weight = 1, StyleSheet = "font-size: 14px; font-weight: bold; color: #e8eaed;" },
            ui:Button{ ID = "cancel", Text = "Cancel", Weight = 0 },
            ui:Button{ ID = "apply",  Text = "Apply", Weight = 0,
                       StyleSheet = "background-color: #1a73e8; color: white; font-weight: bold;" },
        },
        ui:VGap(12),
        ui:VGroup(rows),
        ui:VGroup{ Weight = 1 },   -- stretch: keeps rows top-aligned
    })

local itm = win:GetItems()

-- populate the mode combo boxes
for i = 1, #spots do
    local cb = itm["mode" .. i]
    cb:AddItem("Keep original")
    cb:AddItem("LLM suggestion")
    cb:AddItem("Manual")
    cb.CurrentIndex = LLM  -- default to the LLM suggestion
end

-- Play buttons: jump the playhead a touch before the spot so you get lead-in
for i, s in ipairs(spots) do
    win.On["play" .. i].Clicked = function(ev)
        local lead = math.floor((s.fps or 25) * 0.7)
        tl:SetCurrentTimecode(frame_to_tc(math.max(0, (s.start_frame or 0) - lead), s.fps))
        -- press space in Resolve to hear it (the API has no direct Play())
    end
end

local function json_escape(str)
    str = tostring(str)
    str = str:gsub("\\", "\\\\"):gsub('"', '\\"'):gsub("\n", "\\n"):gsub("\r", "")
    return str
end

win.On.apply.Clicked = function(ev)
    local parts = {}
    for i, s in ipairs(spots) do
        local mode = itm["mode" .. i].CurrentIndex
        local text
        if mode == KEEP then text = s.original
        elseif mode == MANUAL then text = itm["manual" .. i].Text
        else text = s.suggestion end
        parts[#parts + 1] = string.format(
            '{"i": %s, "text": "%s", "mode": %d}',
            tostring(s.i ~= nil and s.i or (i - 1)), json_escape(text), mode)
    end
    local f = io.open(OUTFILE, "w")
    f:write("[" .. table.concat(parts, ",") .. "]")
    f:close()
    print("[NXT Review] wrote " .. #spots .. " decisions -> " .. OUTFILE)
    disp:ExitLoop()
end

win.On.cancel.Clicked = function(ev) disp:ExitLoop() end
win.On.NXTReview.Close = function(ev) disp:ExitLoop() end

win:Show()
disp:RunLoop()
win:Hide()
