"""NTCIP device profiles for the SNMP connector (spec 15.9, draft.19): names, units, scaling, "missing value"
codes and enumerations of the objects that traffic signal controllers (NTCIP 1202), dynamic message signs
(NTCIP 1203), environmental sensor stations / road weather (NTCIP 1204) and transportation sensor systems
(NTCIP 1209) report, plus the global objects (NTCIP 1201) they all share.

Object names, object identifiers, units, value ranges and enumerations derived from NTCIP 1201, NTCIP 1202,
NTCIP 1203, NTCIP 1204 and NTCIP 1209. Copyright by AASHTO / ITE / NEMA. Used by permission.
(No MIB file is shipped; CI checks this table against the published MIBs with net-snmp.)

NTCIP devices are ordinary SNMP agents (v1 and v2c with community names, v3 in newer devices), so polling,
browsing and the read-only guarantee are the SNMP connector's own; this module only names and interprets.
"""
from __future__ import annotations

import re
from typing import NamedTuple

DEVICES = "1.3.6.1.4.1.1206.4.2"          # iso.org.dod.internet.private.enterprises.nema.transportation.devices


class O(NamedTuple):
    name: str
    profile: str
    unit: str                          # after scaling
    scale: float                       # raw value x scale = value in unit
    missing: tuple | range             # raw codes that mean "error or missing value"
    enum: dict | None                  # raw code -> label
    column: bool                       # a table column (instance = row index) rather than a scalar (.0)


PROFILES = {
    "ntcip1202": ("Traffic signal controller (NTCIP 1202)", DEVICES + ".1"),
    "ntcip1203": ("Dynamic message sign (NTCIP 1203)", DEVICES + ".3"),
    "ntcip1204": ("Environmental sensor station / road weather (NTCIP 1204)", DEVICES + ".5"),
    "ntcip1209": ("Transportation sensor system / detector (NTCIP 1209)", DEVICES + ".4"),
    "ntcip1201": ("Global objects (NTCIP 1201: modules, time, events)", DEVICES + ".6"),
}

_REL = {
    "1.1.1": O("maxPhases", "ntcip1202", '', 1, (), None, False),
    "1.1.2.1.2": O("phaseWalk", "ntcip1202", 's', 1, (), None, True),
    "1.1.2.1.3": O("phasePedestrianClear", "ntcip1202", 's', 1, (), None, True),
    "1.1.2.1.4": O("phaseMinimumGreen", "ntcip1202", 's', 1, (), None, True),
    "1.1.2.1.5": O("phasePassage", "ntcip1202", 's', 0.1, (), None, True),
    "1.1.2.1.6": O("phaseMaximum1", "ntcip1202", 's', 1, (), None, True),
    "1.1.2.1.7": O("phaseMaximum2", "ntcip1202", 's', 1, (), None, True),
    "1.1.2.1.8": O("phaseYellowChange", "ntcip1202", 's', 0.1, (), None, True),
    "1.1.2.1.9": O("phaseRedClear", "ntcip1202", 's', 0.1, (), None, True),
    "1.1.2.1.22": O("phaseRing", "ntcip1202", '', 1, (), None, True),
    "1.1.3": O("maxPhaseGroups", "ntcip1202", '', 1, (), None, False),
    "1.1.4.1.2": O("phaseStatusGroupReds", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.3": O("phaseStatusGroupYellows", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.4": O("phaseStatusGroupGreens", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.5": O("phaseStatusGroupDontWalks", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.6": O("phaseStatusGroupPedClears", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.7": O("phaseStatusGroupWalks", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.8": O("phaseStatusGroupVehCalls", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.9": O("phaseStatusGroupPedCalls", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.10": O("phaseStatusGroupPhaseOns", "ntcip1202", '', 1, (), None, True),
    "1.1.4.1.11": O("phaseStatusGroupPhaseNexts", "ntcip1202", '', 1, (), None, True),
    "1.2.1": O("maxVehicleDetectors", "ntcip1202", '', 1, (), None, False),
    "1.2.2.1.4": O("vehicleDetectorCallPhase", "ntcip1202", '', 1, (), None, True),
    "1.2.2.1.13": O("vehicleDetectorAlarms", "ntcip1202", '', 1, (), None, True),
    "1.2.3": O("maxVehicleDetectorStatusGroups", "ntcip1202", '', 1, (), None, False),
    "1.2.4.1.2": O("vehicleDetectorStatusGroupActive", "ntcip1202", '', 1, (), None, True),
    "1.2.4.1.3": O("vehicleDetectorStatusGroupAlarms", "ntcip1202", '', 1, (), None, True),
    "1.2.5.1": O("volumeOccupancySequence", "ntcip1202", '', 1, (), None, False),
    "1.2.5.2": O("volumeOccupancyPeriod", "ntcip1202", 's', 1, (), None, False),
    "1.2.5.3": O("activeVolumeOccupancyDetectors", "ntcip1202", '', 1, (), None, False),
    "1.2.5.4.1.1": O("detectorVolume", "ntcip1202", 'veh', 1, (255,), None, True),
    "1.2.5.4.1.2": O("detectorOccupancy", "ntcip1202", '%', 0.5, range(201, 256), None, True),
    "1.2.7.1.6": O("pedestrianDetectorAlarms", "ntcip1202", '', 1, (), None, True),
    "1.3.5": O("unitControlStatus", "ntcip1202", '', 1, (), {1: 'other', 2: 'systemControl', 3: 'systemStandby', 4: 'backupMode', 5: 'manual', 6: 'timebase', 7: 'interconnect', 8: 'interconnectBackup'}, False),
    "1.3.6": O("unitFlashStatus", "ntcip1202", '', 1, (), {1: 'other', 2: 'notFlash', 3: 'automatic', 4: 'localManual', 5: 'faultMonitor', 6: 'mmu', 7: 'startup', 8: 'preempt'}, False),
    "1.3.7": O("unitAlarmStatus2", "ntcip1202", '', 1, (), None, False),
    "1.3.8": O("unitAlarmStatus1", "ntcip1202", '', 1, (), None, False),
    "1.3.9": O("shortAlarmStatus", "ntcip1202", '', 1, (), None, False),
    "1.3.12.1.2": O("alarmGroupState", "ntcip1202", '', 1, (), None, True),
    "1.4.1": O("coordOperationalMode", "ntcip1202", '', 1, (), None, False),
    "1.4.7.1.2": O("patternCycleTime", "ntcip1202", 's', 1, (), None, True),
    "1.4.7.1.3": O("patternOffsetTime", "ntcip1202", 's', 1, (), None, True),
    "1.4.10": O("coordPatternStatus", "ntcip1202", '', 1, (), None, False),
    "1.4.11": O("localFreeStatus", "ntcip1202", '', 1, (), {1: 'other', 2: 'notFree', 3: 'commandFree', 4: 'transitionFree', 5: 'inputFree', 6: 'coordFree', 7: 'badPlan', 8: 'badCycleTime', 9: 'splitOverrun', 10: 'invalidOffset', 11: 'failed'}, False),
    "1.4.12": O("coordCycleStatus", "ntcip1202", 's', 1, (), None, False),
    "1.4.13": O("coordSyncStatus", "ntcip1202", 's', 1, (), None, False),
    "1.4.14": O("systemPatternControl", "ntcip1202", '', 1, (), None, False),
    "1.5.4": O("timebaseAscActionStatus", "ntcip1202", '', 1, (), None, False),
    "1.6.1": O("maxPreempts", "ntcip1202", '', 1, (), None, False),
    "1.6.2.1.16": O("preemptState", "ntcip1202", '', 1, (), {1: 'other', 2: 'notActive', 3: 'notActiveWithCall', 4: 'entryStarted', 5: 'trackService', 6: 'dwell', 7: 'linkActive', 8: 'exitStarted', 9: 'maxPresence'}, True),
    "1.7.1": O("maxRings", "ntcip1202", '', 1, (), None, False),
    "1.7.6.1.1": O("ringStatus", "ntcip1202", '', 1, (), None, True),
    "1.8.1": O("maxChannels", "ntcip1202", '', 1, (), None, False),
    "1.8.3": O("maxChannelStatusGroups", "ntcip1202", '', 1, (), None, False),
    "1.8.4.1.2": O("channelStatusGroupReds", "ntcip1202", '', 1, (), None, True),
    "1.8.4.1.3": O("channelStatusGroupYellows", "ntcip1202", '', 1, (), None, True),
    "1.8.4.1.4": O("channelStatusGroupGreens", "ntcip1202", '', 1, (), None, True),
    "1.9.1": O("maxOverlaps", "ntcip1202", '', 1, (), None, False),
    "1.9.3": O("maxOverlapStatusGroups", "ntcip1202", '', 1, (), None, False),
    "1.9.4.1.2": O("overlapStatusGroupReds", "ntcip1202", '', 1, (), None, True),
    "1.9.4.1.3": O("overlapStatusGroupYellows", "ntcip1202", '', 1, (), None, True),
    "1.9.4.1.4": O("overlapStatusGroupGreens", "ntcip1202", '', 1, (), None, True),
    "3.1.2": O("dmsSignType", "ntcip1203", '', 1, (), {1: 'other', 2: 'bos', 3: 'cms', 4: 'vmsChar', 5: 'vmsLine', 6: 'vmsFull', 129: 'portableOther', 130: 'portableBOS', 131: 'portableCMS', 132: 'portableVMSChar', 133: 'portableVMSLine', 134: 'portableVMSFull'}, False),
    "3.1.3": O("dmsSignHeight", "ntcip1203", 'mm', 1, (), None, False),
    "3.1.4": O("dmsSignWidth", "ntcip1203", 'mm', 1, (), None, False),
    "3.5.2": O("dmsNumChangeableMsg", "ntcip1203", '', 1, (), None, False),
    "3.5.4": O("dmsFreeChangeableMemory", "ntcip1203", 'B', 1, (), None, False),
    "3.5.8.1.1": O("dmsMessageMemoryType", "ntcip1203", '', 1, (), {1: 'other', 2: 'permanent', 3: 'changeable', 4: 'volatile', 5: 'currentBuffer', 6: 'schedule', 7: 'blank'}, True),
    "3.5.8.1.3": O("dmsMessageMultiString", "ntcip1203", '', 1, (), None, True),
    "3.5.8.1.9": O("dmsMessageStatus", "ntcip1203", '', 1, (), {1: 'notUsed', 2: 'modifying', 3: 'validating', 4: 'valid', 5: 'error', 6: 'modifyReq', 7: 'validateReq', 8: 'notUsedReq'}, True),
    "3.6.5": O("dmsMsgTableSource", "ntcip1203", '', 1, (), None, False),
    "3.6.7": O("dmsMsgSourceMode", "ntcip1203", '', 1, (), {1: 'other', 2: 'local', 3: 'external', 4: 'otherCom1', 5: 'otherCom2', 6: 'otherCom3', 7: 'otherCom4', 8: 'central', 9: 'timebasedScheduler', 10: 'powerRecovery', 11: 'reset', 12: 'commLoss', 13: 'powerLoss', 14: 'endDuration'}, False),
    "3.7.3": O("dmsIllumPhotocellLevelStatus", "ntcip1203", '', 1, (), None, False),
    "3.7.4": O("dmsIllumNumBrightLevels", "ntcip1203", '', 1, (), None, False),
    "3.7.5": O("dmsIllumBrightLevelStatus", "ntcip1203", '', 1, (), None, False),
    "3.7.9": O("dmsIllumLightOutputStatus", "ntcip1203", '', 1, (), None, False),
    "3.9.3": O("dmsCurrentSpeed", "ntcip1203", 'km/h', 1, (), None, False),
    "3.9.5": O("watchdogFailureCount", "ntcip1203", '', 1, (), None, False),
    "3.9.6": O("dmsStatDoorOpen", "ntcip1203", '', 1, (), None, False),
    "3.9.7.1": O("shortErrorStatus", "ntcip1203", '', 1, (), None, False),
    "3.9.7.10": O("controllerErrorStatus", "ntcip1203", '', 1, (), None, False),
    "3.9.7.13.1.4": O("dmsPowerStatus", "ntcip1203", '', 1, (), {1: 'other', 2: 'noError', 3: 'powerFail', 4: 'voltageOutOfSpec', 5: 'currentOutOfSpec'}, True),
    "3.9.7.13.1.5": O("dmsPowerVoltage", "ntcip1203", 'V', 0.01, (), None, True),
    "3.9.7.24.1.4": O("dmsLampStatus", "ntcip1203", '', 1, (), {2: 'noError', 3: 'stuckOff', 4: 'stuckOn'}, True),
    "3.9.7.33.1.3": O("dmsHumiditySensorCurrentReading", "ntcip1203", '%', 1, (), None, True),
    "3.9.7.36.1.3": O("dmsTempSensorCurrentReading", "ntcip1203", '°C', 1, (), None, True),
    "4.1.2": O("sensorSystemStatus", "ntcip1209", '', 1, (), {1: 'other', 2: 'oK', 3: 'initializing', 4: 'pendingConfigurationChange', 5: 'validatingPendingConfiguration', 6: 'diagError', 7: 'activeConfigError', 8: 'pendingConfigError'}, False),
    "4.1.4": O("maxSensorZones", "ntcip1209", '', 1, (), None, False),
    "4.1.5.1.14": O("sensorZoneStatus", "ntcip1209", '', 1, (), {1: 'other', 2: 'oK', 3: 'initializing', 4: 'noActivity', 5: 'maxPresence', 6: 'configurationError', 7: 'erraticCounts', 8: 'disabled', 9: 'overrideActive', 10: 'sensorFailure', 11: 'inputDataIntegrity', 12: 'poorContrast', 13: 'detectionAutoSuspended', 14: 'pairedZoneFault'}, True),
    "4.1.7": O("sensorTechnology", "ntcip1209", '', 1, (), {1: 'other', 2: 'inductiveLoop', 3: 'machineVision'}, False),
    "4.3.1.1.1": O("endTime", "ntcip1209", 's', 1, (), None, True),
    "4.3.1.1.2": O("volumeData", "ntcip1209", 'veh', 1, (65535,), None, True),
    "4.3.1.1.3": O("percentOccupancy", "ntcip1209", '%', 0.1, (65535,), None, True),
    "4.3.1.1.4": O("speedData", "ntcip1209", 'km/h', 0.1, (65535,), None, True),
    "4.3.1.1.5": O("zoneStatus", "ntcip1209", '', 1, (), {1: 'other', 2: 'oK', 3: 'initializing', 4: 'noActivity', 5: 'maxPresence', 6: 'configurationError', 7: 'erraticCounts', 8: 'disabled', 9: 'overrideActive', 10: 'sensorFailure'}, True),
    "4.3.4.1.4": O("sampleVolumeData", "ntcip1209", 'veh', 1, (65535,), None, True),
    "4.3.4.1.5": O("samplePercentOccupancy", "ntcip1209", '%', 0.1, (65535,), None, True),
    "4.3.4.1.6": O("sampleSpeedData", "ntcip1209", 'km/h', 0.1, (65535,), None, True),
    "4.3.4.1.7": O("sampleZoneStatus", "ntcip1209", '', 1, (), {1: 'other', 2: 'oK', 3: 'initializing', 4: 'noActivity', 5: 'maxPresence', 6: 'configurationError', 7: 'erraticCounts', 8: 'disabled', 9: 'overrideActive', 10: 'sensorFailure', 11: 'inputDataIntegrity', 12: 'poorContrast', 13: 'detectionAutoSuspended', 14: 'pairedZoneFault'}, True),
    "4.4.3.1.5": O("zoneFaultCount", "ntcip1209", '', 1, (), None, True),
    "5.1.7.4": O("essAtmosphericPressure", "ntcip1204", 'hPa', 0.1, (65535,), None, False),
    "5.1.11.1": O("essAvgWindDirection", "ntcip1204", '°', 1, (361,), None, False),
    "5.1.11.2": O("essAvgWindSpeed", "ntcip1204", 'm/s', 0.1, (65535,), None, False),
    "5.1.11.41": O("essMaxWindGustSpeed", "ntcip1204", 'm/s', 0.1, (65535,), None, False),
    "5.1.11.43": O("essMaxWindGustDir", "ntcip1204", '°', 1, (361,), None, False),
    "5.1.13.3": O("essRelativeHumidity", "ntcip1204", '%', 1, (101,), None, False),
    "5.1.13.14": O("essPrecipRate", "ntcip1204", 'g/m²/s', 0.1, (65535,), None, False),
    "5.1.13.19": O("essPrecipitationOneHour", "ntcip1204", 'mm', 0.1, (65535,), None, False),
    "5.1.13.23": O("essPrecipitation24Hours", "ntcip1204", 'mm', 0.1, (65535,), None, False),
    "5.1.14.24": O("essSolarRadiation", "ntcip1204", 'J/m²', 1, (65535,), None, False),
    "5.2.1.1": O("essNtcipCategory", "ntcip1204", '', 1, (), {1: 'other', 2: 'permanent', 3: 'transportable', 4: 'mobile'}, False),
    "5.2.2.1": O("essLatitude", "ntcip1204", '°', 1e-6, (90000001,), None, False),
    "5.2.2.2": O("essLongitude", "ntcip1204", '°', 1e-6, (180000001,), None, False),
    "5.2.4.2": O("essSpotWindSpeed", "ntcip1204", 'm/s', 0.1, (65535,), None, False),
    "5.2.4.3": O("essWindSituation", "ntcip1204", '', 1, (), {1: 'other', 2: 'unknown', 3: 'calm', 4: 'lightBreeze', 5: 'moderateBreeze', 6: 'strongBreeze', 7: 'gale', 8: 'moderateGale', 9: 'strongGale', 10: 'stormWinds', 11: 'hurricaneForceWinds', 12: 'gustyWinds'}, False),
    "5.2.5.2.1.3": O("essAirTemperature", "ntcip1204", '°C', 0.1, (1001,), None, True),
    "5.2.5.3": O("essWetbulbTemp", "ntcip1204", '°C', 0.1, (1001,), None, False),
    "5.2.5.4": O("essDewpointTemp", "ntcip1204", '°C', 0.1, (1001,), None, False),
    "5.2.5.5": O("essMaxTemp", "ntcip1204", '°C', 0.1, (1001,), None, False),
    "5.2.5.6": O("essMinTemp", "ntcip1204", '°C', 0.1, (1001,), None, False),
    "5.2.6.1": O("essWaterDepth", "ntcip1204", 'cm', 1, (65535,), None, False),
    "5.2.6.5": O("essPrecipYesNo", "ntcip1204", '', 1, (), {1: 'precip', 2: 'noPrecip', 3: 'error'}, False),
    "5.2.6.6": O("essPrecipSituation", "ntcip1204", '', 1, (), {1: 'other', 2: 'unknown', 3: 'noPrecipitation', 4: 'unidentifiedSlight', 5: 'unidentifiedModerate', 6: 'unidentifiedHeavy', 7: 'snowSlight', 8: 'snowModerate', 9: 'snowHeavy', 10: 'rainSlight', 11: 'rainModerate', 12: 'rainHeavy', 13: 'frozenPrecipitationSlight', 14: 'frozenPrecipitationModerate', 15: 'frozenPrecipitationHeavy'}, False),
    "5.2.6.7": O("essIceThickness", "ntcip1204", 'mm', 1, (65535,), None, False),
    "5.2.6.12.1.2": O("waterLevelSensorReading", "ntcip1204", 'cm', 1, (65535,), None, True),
    "5.2.8.1": O("essVisibility", "ntcip1204", 'm', 0.1, (1000001,), None, False),
    "5.2.8.3": O("essVisibilitySituation", "ntcip1204", '', 1, (), {1: 'other', 2: 'unknown', 3: 'clear', 4: 'fogNotPatchy', 5: 'patchyFog', 6: 'blowingSnow', 7: 'smoke', 8: 'seaSpray', 9: 'vehicleSpray', 10: 'blowingDustOrSand', 11: 'sunGlare', 12: 'swarmsOfInsects'}, False),
    "5.2.9.2.1.7": O("essSurfaceStatus", "ntcip1204", '', 1, (), {1: 'other', 2: 'error', 3: 'dry', 4: 'traceMoisture', 5: 'wet', 6: 'chemicallyWet', 7: 'iceWarning', 8: 'iceWatch', 9: 'snowWarning', 10: 'snowWatch', 11: 'absorption', 12: 'dew', 13: 'frost', 14: 'absorptionAtDewpoint'}, True),
    "5.2.9.2.1.8": O("essSurfaceTemperature", "ntcip1204", '°C', 0.1, (1001,), None, True),
    "5.2.9.2.1.9": O("essPavementTemperature", "ntcip1204", '°C', 0.1, (1001,), None, True),
    "5.2.9.2.1.10": O("essSurfaceWaterDepth", "ntcip1204", 'mm', 1, (255,), None, True),
    "5.2.9.2.1.13": O("essSurfaceFreezePoint", "ntcip1204", '°C', 0.1, (1001,), None, True),
    "5.2.9.2.1.14": O("essSurfaceBlackIceSignal", "ntcip1204", '', 1, (), {1: 'other', 2: 'noIce', 3: 'blackIce', 4: 'detectorError'}, True),
    "5.2.9.2.1.15": O("essPavementSensorError", "ntcip1204", '', 1, (), {1: 'other', 2: 'none', 3: 'noResponse', 4: 'cutCable', 5: 'shortCircuit', 6: 'dirtyLens'}, True),
    "5.2.9.2.1.16": O("essSurfaceIceOrWaterDepth", "ntcip1204", 'mm', 0.1, (65535,), None, True),
    "5.2.9.2.1.22": O("pavementSensorSurfaceCondition", "ntcip1204", '', 1, (), {1: 'other', 2: 'error', 3: 'dry', 4: 'moist', 5: 'chemicallyMoist', 6: 'wet', 7: 'chemicallyWet', 8: 'standingWater', 9: 'frost', 10: 'slush', 11: 'snow', 12: 'ice', 13: 'noReport'}, True),
    "5.2.9.2.1.24": O("pavementSensorFrictionCoefficient", "ntcip1204", '', 0.01, (101,), None, True),
    "5.2.9.4.1.5": O("essSubSurfaceTemperature", "ntcip1204", '°C', 0.1, (1001,), None, True),
    "5.2.9.4.1.7": O("essSubSurfaceMoisture", "ntcip1204", '%', 1, (101,), None, True),
    "5.2.12.1": O("essCO", "ntcip1204", 'ppm', 1, (255,), None, False),
    "5.2.12.2": O("essCO2", "ntcip1204", 'ppm', 1, (65535,), None, False),
    "5.2.12.4": O("essNO2", "ntcip1204", 'ppb', 1, (255,), None, False),
    "5.2.12.6": O("essO3", "ntcip1204", 'ppb', 1, (255,), None, False),
    "5.2.12.7": O("essPM10", "ntcip1204", 'µg/m³', 1, (65535,), None, False),
    "5.2.12.9": O("essPM25", "ntcip1204", 'µg/m³', 1, (65535,), None, False),
    "5.2.15.1": O("essDoorStatus", "ntcip1204", '', 1, (), None, False),
    "5.2.15.2": O("essBatteryStatus", "ntcip1204", '%', 1, (101,), None, False),
    "5.2.15.3": O("essLineVolts", "ntcip1204", 'V', 2, (255,), None, False),
    "6.1.2": O("globalMaxModules", "ntcip1201", '', 1, (), None, False),
    "6.1.3.1.3": O("moduleMake", "ntcip1201", '', 1, (), None, True),
    "6.1.3.1.4": O("moduleModel", "ntcip1201", '', 1, (), None, True),
    "6.1.3.1.5": O("moduleVersion", "ntcip1201", '', 1, (), None, True),
    "6.1.3.1.6": O("moduleType", "ntcip1201", '', 1, (), {1: 'other', 2: 'hardware', 3: 'software'}, True),
    "6.2.2": O("dbErrorType", "ntcip1201", '', 1, (), {1: 'tooBig', 2: 'noSuchName', 3: 'badValue', 4: 'readOnly', 5: 'genError', 6: 'updateError', 7: 'noError'}, False),
    "6.3.1": O("globalTime", "ntcip1201", 's', 1, (), None, False),
    "6.3.2": O("globalDaylightSaving", "ntcip1201", '', 1, (), {1: 'other', 2: 'disableDST', 3: 'enableUSDST', 4: 'enableEuropeDST', 5: 'enableAustraliaDST', 6: 'enableTasmaniaDST', 7: 'enableEgyptDST', 8: 'enableNamibiaDST', 9: 'enableIraqDST', 10: 'enableMangoliaDST', 11: 'enableIranDST', 12: 'enableFijiDST', 13: 'enableNewZealandDST', 14: 'enableTongaDST', 15: 'enableCubaDST', 16: 'enableBrazilDST', 17: 'enableChileDST', 18: 'enableFalklandsDST', 19: 'enableParaguayDST'}, False),
    "6.3.4": O("globalLocalTimeDifferential", "ntcip1201", 's', 1, (), None, False),
    "6.3.6": O("controllerLocalTime", "ntcip1201", 's', 1, (), None, False),
    "6.4.7": O("numEvents", "ntcip1201", '', 1, (), None, False),
}
OBJECTS: dict[str, O] = {f"{DEVICES}.{k}": v for k, v in _REL.items()}

# bit meanings of bitmap objects (bit 0 = least significant)
BITS = {
    "unitAlarmStatus1": ["cycleFault", "coordFault", "coordFail", "cycleFail", "mmuFlash", "localFlash", "localFree", "coordActive"],
    "unitAlarmStatus2": ["powerRestart", "lowBattery", "responseFault", "externalStart", "stopTime", "offsetTransitioning"],
    "shortAlarmStatus": ["preempt", "tfFlash", "localCycleZero", "localOverride", "coordinationAlarm", "detectorFault", "nonCriticalAlarm",
                         "criticalAlarm"],
    "shortErrorStatus": ["other", "communications", "power", "attachedDevice", "lamp", "pixel", "photocell", "message", "controller",
                         "temperatureWarning", None, "criticalTemperature", None, None, "humidityWarning", "invisibleDefaultText"],
}
# bitmask groups: one bit per phase / channel / overlap / detector, 8 per group row
GROUPS = {"phaseStatusGroup": "phase", "channelStatusGroup": "channel", "overlapStatusGroup": "overlap",
          "vehicleDetectorStatusGroup": "detector"}
MEMORY_TYPES = {1: "other", 2: "permanent", 3: "changeable", 4: "volatile", 5: "currentBuffer", 6: "schedule", 7: "blank"}
_KEYS = sorted(OBJECTS, key=lambda o: tuple(int(x) for x in o.split(".")), reverse=True)


def lookup(oid: str) -> tuple[O, str] | None:
    """'...1.1.4.1.4.1' -> (phaseStatusGroupGreens, '1'); None when the OID is not an NTCIP object we know."""
    oid = oid.strip(".")
    if not oid.startswith(DEVICES + "."):
        return None
    for base in _KEYS:
        if oid == base or oid.startswith(base + "."):
            return OBJECTS[base], oid[len(base) + 1:]
    return None


def name_of(oid: str) -> str | None:
    hit = lookup(oid)
    if not hit:
        return None
    obj, inst = hit
    return obj.name + (f".{inst}" if inst else "")


def profile_of(oid: str) -> str | None:
    hit = lookup(oid)
    return hit[0].profile if hit else None


def group_member(name: str, index: str, bit: int) -> str | None:
    """phaseStatusGroupGreens, row '2', bit 3 -> 'phase 12 green'."""
    for prefix, what in GROUPS.items():
        if name.startswith(prefix) and index.isdigit():
            state = name[len(prefix):]
            state = re.sub(r"(?<!^)([A-Z])", r" \1", state).lower().removeprefix("phase ")
            state = state[:-1] if state.endswith("s") else state
            return f"{what} {(int(index) - 1) * 8 + bit + 1} {state}"
    return None


def label(obj: O, raw: int) -> str | None:
    return obj.enum.get(raw) if obj.enum else None


def is_missing(obj: O, raw) -> bool:
    return isinstance(raw, int) and raw in obj.missing


_TAG = re.compile(r"\[(np|nl)[0-9]*\]|\[[^\]]*\]", re.I)


def multi_to_text(multi: str) -> str:
    """NTCIP 1203 MULTI markup -> the text a driver reads: tags dropped, [nl] -> ' / ', [np] -> ' || ', [[ -> [."""
    out, i = [], 0
    multi = multi.replace("[[", "\x00").replace("]]", "\x01")
    for m in _TAG.finditer(multi):
        out.append(multi[i:m.start()])
        tag = m.group(0).lower()
        out.append(" || " if tag.startswith("[np") else " / " if tag.startswith("[nl") else "")
        i = m.end()
    out.append(multi[i:])
    text = "".join(out).replace("\x00", "[").replace("\x01", "]")
    return re.sub(r"\s+", " ", text).strip(" /|")


def message_id(raw: bytes) -> str:
    """MessageIDCode (memory type, message number, CRC) -> 'changeable 3'."""
    if len(raw) < 3:
        return raw.hex()
    return f"{MEMORY_TYPES.get(raw[0], raw[0])} {int.from_bytes(raw[1:3], 'big')}"
