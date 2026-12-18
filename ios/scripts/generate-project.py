#!/usr/bin/env python3
"""Generate a portable Xcode project without installing build-system plugins."""
from pathlib import Path
import hashlib,json
ROOT=Path(__file__).resolve().parents[1]
objects={}
def uid(name):return hashlib.sha256(name.encode()).hexdigest()[:24].upper()
def add(identity,**data):
    key=uid(identity);objects[key]=data;return key

def encode(v,depth=0):
    pad='\t'*depth
    if isinstance(v,dict):return '{\n'+''.join(pad+'\t'+str(k)+' = '+encode(val,depth+1)+';\n' for k,val in v.items())+pad+'}'
    if isinstance(v,list):return '(\n'+''.join(pad+'\t'+encode(i,depth+1)+',\n' for i in v)+pad+')'
    if isinstance(v,int):return str(v)
    return json.dumps(str(v),ensure_ascii=False)

sources=[];refs=[]
for path in sorted((ROOT/'ShengXu').rglob('*.swift')):
    ref=add(str(path.relative_to(ROOT)),isa='PBXFileReference',lastKnownFileType='sourcecode.swift',path=str(path.relative_to(ROOT)),sourceTree='<group>')
    refs.append(ref);sources.append(add('build:'+str(path),isa='PBXBuildFile',fileRef=ref))
resources=[]
for rel,kind in [('ShengXu/Resources/Assets.xcassets','folder.assetcatalog'),('ShengXu/Resources/PrivacyInfo.xcprivacy','text.xml')]:
    ref=add(rel,isa='PBXFileReference',lastKnownFileType=kind,path=rel,sourceTree='<group>');refs.append(ref);resources.append(add('build:'+rel,isa='PBXBuildFile',fileRef=ref))
plist=add('plist',isa='PBXFileReference',lastKnownFileType='text.plist.xml',path='ShengXu/Info.plist',sourceTree='<group>');refs.append(plist)
product=add('product',isa='PBXFileReference',explicitFileType='wrapper.application',includeInIndex=0,path='ShengXu.app',sourceTree='BUILT_PRODUCTS_DIR')
products=add('products',isa='PBXGroup',children=[product],name='Products',sourceTree='<group>')
main=add('main',isa='PBXGroup',children=refs+[products],sourceTree='<group>')
package=add('package',isa='XCLocalSwiftPackageReference',relativePath='ShengXuCore')
dependency=add('package-product',isa='XCSwiftPackageProductDependency',package=package,productName='ShengXuCore')
frameworkFile=add('framework-file',isa='PBXBuildFile',productRef=dependency)
iconPhase=add('icon',isa='PBXShellScriptBuildPhase',buildActionMask=2147483647,files=[],inputPaths=['$(SRCROOT)/ShengXu/Resources/AppIcon.base64'],outputPaths=['$(SRCROOT)/ShengXu/Resources/Assets.xcassets/AppIcon.appiconset/AppIcon.png'],runOnlyForDeploymentPostprocessing=0,shellPath='/bin/sh',shellScript='/usr/bin/base64 --decode < "$SCRIPT_INPUT_FILE_0" > "$SCRIPT_OUTPUT_FILE_0"\n')
sourcePhase=add('sources',isa='PBXSourcesBuildPhase',buildActionMask=2147483647,files=sources,runOnlyForDeploymentPostprocessing=0)
resourcePhase=add('resources',isa='PBXResourcesBuildPhase',buildActionMask=2147483647,files=resources,runOnlyForDeploymentPostprocessing=0)
frameworkPhase=add('frameworks',isa='PBXFrameworksBuildPhase',buildActionMask=2147483647,files=[frameworkFile],runOnlyForDeploymentPostprocessing=0)
projectConfigs=[];targetConfigs=[]
for name in ['Debug','Release']:
    common={'CLANG_ENABLE_MODULES':'YES','CLANG_ENABLE_OBJC_ARC':'YES','SDKROOT':'iphoneos','IPHONEOS_DEPLOYMENT_TARGET':'17.0','SWIFT_VERSION':'5.0','SWIFT_STRICT_CONCURRENCY':'complete','ENABLE_USER_SCRIPT_SANDBOXING':'YES'}
    common.update({'SWIFT_OPTIMIZATION_LEVEL':'-Onone','SWIFT_ACTIVE_COMPILATION_CONDITIONS':'DEBUG $(inherited)','DEBUG_INFORMATION_FORMAT':'dwarf'} if name=='Debug' else {'SWIFT_COMPILATION_MODE':'wholemodule','SWIFT_OPTIMIZATION_LEVEL':'-O','DEBUG_INFORMATION_FORMAT':'dwarf-with-dsym','VALIDATE_PRODUCT':'YES'})
    projectConfigs.append(add('project-'+name,isa='XCBuildConfiguration',buildSettings=common,name=name))
    targetConfigs.append(add('target-'+name,isa='XCBuildConfiguration',name=name,buildSettings={'PRODUCT_BUNDLE_IDENTIFIER':'org.wfhai.shengxu','PRODUCT_NAME':'$(TARGET_NAME)','GENERATE_INFOPLIST_FILE':'NO','INFOPLIST_FILE':'ShengXu/Info.plist','CODE_SIGN_STYLE':'Automatic','MARKETING_VERSION':'0.1.0','CURRENT_PROJECT_VERSION':'1','TARGETED_DEVICE_FAMILY':'1,2','SUPPORTED_PLATFORMS':'iphoneos iphonesimulator','ASSETCATALOG_COMPILER_APPICON_NAME':'AppIcon','ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME':'AccentColor','LD_RUNPATH_SEARCH_PATHS':['$(inherited)','@executable_path/Frameworks'],'SUPPORTS_MACCATALYST':'NO'}))
projectList=add('project-configs',isa='XCConfigurationList',buildConfigurations=projectConfigs,defaultConfigurationIsVisible=0,defaultConfigurationName='Release')
targetList=add('target-configs',isa='XCConfigurationList',buildConfigurations=targetConfigs,defaultConfigurationIsVisible=0,defaultConfigurationName='Release')
target=add('target',isa='PBXNativeTarget',buildConfigurationList=targetList,buildPhases=[iconPhase,sourcePhase,frameworkPhase,resourcePhase],buildRules=[],dependencies=[],name='ShengXu',packageProductDependencies=[dependency],productName='ShengXu',productReference=product,productType='com.apple.product-type.application')
project=add('project',isa='PBXProject',attributes={'BuildIndependentTargetsInParallel':'YES','LastUpgradeCheck':'1600','TargetAttributes':{target:{'CreatedOnToolsVersion':'16.0','ProvisioningStyle':'Automatic'}}},buildConfigurationList=projectList,compatibilityVersion='Xcode 15.0',developmentRegion='zh-Hant',hasScannedForEncodings=0,knownRegions=['zh-Hant','en','Base'],mainGroup=main,productRefGroup=products,projectDirPath='',projectRoot='',targets=[target],packageReferences=[package])
dir=ROOT/'ShengXu.xcodeproj';dir.mkdir(exist_ok=True)
(dir/'project.pbxproj').write_text('// !$*UTF8*$!\n'+encode({'archiveVersion':1,'classes':{},'objectVersion':60,'objects':objects,'rootObject':project})+'\n')
schemes=dir/'xcshareddata/xcschemes';schemes.mkdir(parents=True,exist_ok=True)
(schemes/'ShengXu.xcscheme').write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<Scheme LastUpgradeVersion="1600" version="1.3">
<BuildAction parallelizeBuildables="YES" buildImplicitDependencies="YES"><BuildActionEntries><BuildActionEntry buildForTesting="YES" buildForRunning="YES" buildForProfiling="YES" buildForArchiving="YES" buildForAnalyzing="YES"><BuildableReference BuildableIdentifier="primary" BlueprintIdentifier="{target}" BuildableName="ShengXu.app" BlueprintName="ShengXu" ReferencedContainer="container:ShengXu.xcodeproj"/></BuildActionEntry></BuildActionEntries></BuildAction>
<TestAction buildConfiguration="Debug" selectedDebuggerIdentifier="Xcode.DebuggerFoundation.Debugger.LLDB" selectedLauncherIdentifier="Xcode.IDEFoundation.Launcher.LLDB" shouldUseLaunchSchemeArgsEnv="YES"><Testables/></TestAction>
<LaunchAction buildConfiguration="Debug" selectedDebuggerIdentifier="Xcode.DebuggerFoundation.Debugger.LLDB" selectedLauncherIdentifier="Xcode.IDEFoundation.Launcher.LLDB" launchStyle="0" useCustomWorkingDirectory="NO" ignoresPersistentStateOnLaunch="NO" debugDocumentVersioning="YES" debugServiceExtension="internal" allowLocationSimulation="YES"><BuildableProductRunnable runnableDebuggingMode="0"><BuildableReference BuildableIdentifier="primary" BlueprintIdentifier="{target}" BuildableName="ShengXu.app" BlueprintName="ShengXu" ReferencedContainer="container:ShengXu.xcodeproj"/></BuildableProductRunnable></LaunchAction>
<ProfileAction buildConfiguration="Release" shouldUseLaunchSchemeArgsEnv="YES" savedToolIdentifier="" useCustomWorkingDirectory="NO" debugDocumentVersioning="YES"><BuildableProductRunnable runnableDebuggingMode="0"><BuildableReference BuildableIdentifier="primary" BlueprintIdentifier="{target}" BuildableName="ShengXu.app" BlueprintName="ShengXu" ReferencedContainer="container:ShengXu.xcodeproj"/></BuildableProductRunnable></ProfileAction>
<AnalyzeAction buildConfiguration="Debug"/><ArchiveAction buildConfiguration="Release" revealArchiveInOrganizer="YES"/>
</Scheme>''')
print(dir)
