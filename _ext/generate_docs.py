from __future__ import annotations
from git import Repo
from jinja2 import Environment, FileSystemLoader
import json
from typing import Any
import os
import re
import shutil
from tqdm import tqdm
from sphinx.application import Sphinx
from sphinx.config import Config
from sphinx.util.typing import ExtensionMetadata

DATA_ASSETS_PATH = "data/assets"

# Where the generated reference pages are written. The folders are listed in .gitignore
OUTPUT_FOLDER = "reference"
FOLDER_NAME_ASSETS = "asset-components"
FOLDER_NAME_SCRIPTING = "scripting-api"

##########################################################################################
#                           ASSET COMPONENTS HELPER FUNCTIONS                            #
##########################################################################################
def copy_local_folder(asset_examples_output: str, local_openspace_folder: str) -> str:
  print(f"Using local OpenSpace folder {local_openspace_folder}")
  print(f"Copying {DATA_ASSETS_PATH} to {asset_examples_output}...")

  # If a local folders was provided, we don't have to do any of the cloning work, but we
  # must copy the files for any potential `literalinclude` directive to work
  os.makedirs(os.path.join(asset_examples_output, "data"), exist_ok=True)
  source_path = os.path.join(local_openspace_folder, DATA_ASSETS_PATH)
  destination_path = os.path.join(asset_examples_output, DATA_ASSETS_PATH)
  if os.path.exists(destination_path):
    shutil.rmtree(destination_path)
  shutil.copytree(source_path, destination_path)
  print(f"Done copying asset files")

  return os.path.abspath(destination_path)


def find_release_tag(repo: Repo, docs_branch: str | None) -> str | None:
  """
  Finds the newest OpenSpace release tag that matches the name of a docs release branch,
  for example `releases/v0.21` gives `releases/v0.21.4` if that is the newest 0.21.x tag.
  The names cannot match exactly: the docs branches only have a major and a minor number,
  while the OpenSpace tags also have a patch number.
  Returns None if the branch is not a release branch or if no matching tag exists
  """
  # Only docs branches named `releases/vMAJOR.MINOR` are release branches. Any other name,
  # such as master, an empty name (a local build) or a feature branch, is not handled here
  match = re.fullmatch(r"releases/v(\d+)\.(\d+)", docs_branch or "")
  if not match:
    return None

  # All tags for this release series start with the same prefix, for example
  # `releases/v0.21.`, followed by the patch number
  prefix = f"releases/v{match.group(1)}.{match.group(2)}."

  # Collect the patch numbers of the matching tags. The patch number has to be compared as
  # a number, as a string comparison would rank 9 above 10. The check for digits skips
  # tags with a suffix, such as a release candidate
  patches: dict[int, str] = {}
  for tag in repo.tags:
    suffix = tag.name[len(prefix):]
    if tag.name.startswith(prefix) and suffix.isdigit():
      patches[int(suffix)] = tag.name

  # The newest release is the one with the highest patch number
  return patches[max(patches)] if patches else None


def clone_github_release(asset_examples_output: str, tag_or_branch: str) -> str:
  """
  Clones asset directory from OpenSpace git repository
  Can check out a release tag or branch. Default is latest master.
  Returns absolute path to the asset folder
  """

  # Initialize the git repo of OpenSpace repo in the output folder
  repo = Repo.init(asset_examples_output)
  # Create a new remote if there isn't one already created
  origin = repo.remotes[0] if len(repo.remotes) > 0 else None
  if not origin:
    print("No remote origin found. Creating OpenSpace remote...")
    origin = repo.create_remote("origin", "https://github.com/OpenSpace/OpenSpace")

  print(f"Fetching OpenSpace... this might take a while")
  origin.fetch(depth=1, tags=True)

  # On Read the Docs, the name of the docs branch that is built is known. If that is a
  # release branch, use the matching OpenSpace release tag instead of the requested name
  docs_branch = os.environ.get("READTHEDOCS_GIT_IDENTIFIER")
  release_tag = find_release_tag(repo, docs_branch)
  if release_tag:
    tag_or_branch = release_tag
  elif re.fullmatch(r"releases/v\d+\.\d+", docs_branch or ""):
    # Silently falling back would build release documentation from the wrong assets
    raise RuntimeError(
      f"The docs branch '{docs_branch}' is a release branch, but the OpenSpace "
      f"repository has no matching release tag '{docs_branch}.*'"
    )

  # Find the tag or branch to use. An empty name means the latest master. Any other name
  # has to exist, as falling back to master would silently use the wrong assets
  ref: str = ""
  if not tag_or_branch:
    ref = "origin/master"
  elif repo.tag(tag_or_branch) in repo.tags or tag_or_branch in repo.references:
    ref = tag_or_branch
  elif f"origin/{tag_or_branch}" in repo.references:
    ref = f"origin/{tag_or_branch}"
  else:
    raise RuntimeError(
      f"'{tag_or_branch}' is neither a tag nor a branch in the OpenSpace repository"
    )

  # Clone the assets folder from the selected tag or branch
  print(f"Downloading assets examples from '{ref}'...")
  print(f"Cloning OpenSpace... this might take a while")
  # Only clone the assets from the repository to speed up the build time
  git = repo.git()
  git.checkout(ref, "--", DATA_ASSETS_PATH)
  print("Done cloning assets folder from OpenSpace repository")

  return os.path.abspath(os.path.join(asset_examples_output, DATA_ASSETS_PATH))


def assets_in_path_recursive(root: str) -> list[str]:
  """
  Find all .asset files in the root dir and subdirs
  """
  filenames: list[str] = []

  for path, _, files in os.walk(root):
    for file in files:
      if file.endswith(".asset"):
        filenames.append(os.path.join(path, file))
  return filenames


def assets_in_path(path: str) -> list[str]:
  """
  Find all .assets in directory - no subdirs
  """
  filenames = [filename for filename in os.listdir(path) if filename.endswith(".asset")]
  # Prepend the path to the filename
  return list(map(lambda filename: os.path.join(path, filename), filenames))


def get_lines_and_content_from_file(asset_file: str, regex: str, look_for_header: bool = False) -> dict[str, Any] | None:
  """
  Matches an asset component name with the words in a file
  Returns the content of the file and the lines where the
  matches occured, as well as the header if specified
  """
  lines: list[int] = []
  is_header_comment = True
  header = ""
  content = ""
  description = ""
  LUA_COMMENT = "--"
  LITERAL_INCLUDE = "```{literalinclude} "
  header_finished = 0
  with open(asset_file, "r", encoding="utf8") as file:
    if not file.readable():
      raise Exception(f"Could not open file {asset_file}")

    # Read file line by line
    for l_no, line in enumerate(file, 1):
      # Check for header comment at top of file
      if not line.startswith(LUA_COMMENT):
        is_header_comment = False

      # If we are in header comment, split into header and description
      if look_for_header and is_header_comment:
        # Remove the beginning of the line that marks it being a Lua comment
        comment = line[len(LUA_COMMENT):].lstrip()

        # If the comment is empty after stipping the comment marker and whitespace, it
        # was an empty line, which we want to keep to preserve paragraph separation. So
        # add it again
        if len(comment) == 0:
            description += "\n\n"

        if l_no == 1:
          # The first line becomes the header
          header = comment
        else:
          if comment.startswith(LITERAL_INCLUDE):
            # Literal includes have to be handled a bit separately. While writing examples
            # we want to pretend that the file we are including is relative to the Lua
            # file, but for Sphinx, it is relative to the Markdown file. To solve this, we
            # make use of the fact that Sphinx will treat any path to a literalinclude
            # that starts with a / as a path relative to the _base folder_. So we can
            # switch out the path at the last minute and make sure that it gets correctly
            # included
            path = comment[len(LITERAL_INCLUDE):]

            # We need to get the path to the asset file relative to the base folder
            full_folder = os.path.dirname(asset_file)
            rel_folder = os.path.relpath(full_folder)
            comment = f"{LITERAL_INCLUDE} /{rel_folder}/{path}"

          description += comment
          header_finished = l_no + 1
      # Else, get the content of the example
      else:
        content += line
        # Search for the regex pattern
        if re.search(regex, line):
          # If the header has been removed we need to adjust the line number
          lines.append(l_no - header_finished)

  # If there were any matches to regex, set the content as the example
  if len(lines) > 0:
    return {
      "header": header,
      "description": description,
      "content": content,
      "lines": lines
    }
  else:
    return None


def find_shortest_asset_in_path(asset_files: list[str], name: str) -> dict[str, Any] | None:
  """
  Takes an asset component name and matches it to all provided files and then return the
  shortest asset with matches.
  """
  # Find first example matching the asset component (files are sorted by length)
  for asset_file in asset_files:
    # Search for Type = "<name>"
    regex = r"Type = \"" + name + r"\""
    example = get_lines_and_content_from_file(asset_file, regex)
    if example:
      return example
  # If nothing found, return None
  return None


# Returns the list of examples and as a second argument whether there are hand-written
# dedicated examples
def find_asset_examples(assets_folder: str, category: str, name: str, folder_asset_files: list[str], example_asset_files: list[str]) -> tuple[list[dict[str, Any]], bool]:
  """
  Search through all example assets for the component name
  Returns file content and line numbers for where the name occurs
  """
  examples_folder = os.path.join(assets_folder, "examples")

  # Search pass 1
  # Look up folder "assets/<category>/<assetcomponentname>/" and see if it exists. If it
  # does, add all files in that folder (no subdirectories)
  asset_directory = os.path.join(examples_folder, os.path.join(category, name).lower())
  if os.path.exists(asset_directory):
    filenames = assets_in_path(asset_directory)
    examples: list[dict[str, Any]] = []
    for filename in filenames:
      # We search for the asset component <name> or "<name>"
      regex = r"\b" + name + r"\b|\b\"" + name + r"\"\b"
      example = get_lines_and_content_from_file(filename, regex, True)
      if example:
        examples.append(example)
    return examples, True

  # Search pass 2
  # Search through all assets in the **examples** folder and add the shortest asset
  example = find_shortest_asset_in_path(example_asset_files, name)
  if example:
    return [ example ], False

  # Search pass 3
  # Search through all assets in the **assets** folder and add the shortest asset
  example = find_shortest_asset_in_path(folder_asset_files, name)
  if example:
    return [ example ], False

  # If nothing found, return empty array
  return [], False


def group_members_by_optionality(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """
  Group members by optionality while preserving the alphabetical order
  """
  non_optional_indices: list[int] = []
  optional_indices: list[int] = []
  for i, member in enumerate(members):
    if member["optional"]:
      optional_indices.append(i)
    else:
      non_optional_indices.append(i)
  indices = non_optional_indices + optional_indices
  return [ members[i] for i in indices ]


def find_asset_screenshot(name: str) -> str | None:
  """
  Find a screenshot in the images folder with the exact same name as the component
  """
  img_path = f"_static/images/renderables/{name}.png"
  return img_path if os.path.exists(img_path) else None

##########################################################################################
#                              SCRIPTING API HELPER FUNCTIONS                            #
##########################################################################################

def parse_doxygen_comments(library: dict[str, Any]) -> dict[str, Any]:
  """
  This function modifies the scripting library so that the doxygen comments are added to
  the arguments.
  Supported doxygen parameters: \\param \\return \\code
  """
  for function in library["functions"]:
    [help_text, _, return_description] = function["help"].partition("\\\\return")

    # Parse code blocks
    help_text = help_text.replace("\\\\code", "\n:::{code-block} lua\n")
    help_text = help_text.replace("\\\\endcode", "\n:::")

    # Split help text into parameters and return type
    help_text = help_text.split("\\\\param ")
    # First substring will be the description
    description = help_text[0].strip()
    # Add to the dictionary
    function["help"] = description
    # Collect the params, everything after the 1st
    params = help_text[1:]
    identifiers: list[str] = []
    argument_descriptions: list[str] = []
    for param in params:
      [identifier, _, params_description] = param.partition(" ")
      identifiers.append(identifier)
      argument_descriptions.append(params_description)

      # Add params to the dictionary
      for argument in function["arguments"]:
        if argument["name"] in identifiers:
          index = identifiers.index(argument["name"])
          argument["description"] = argument_descriptions[index]
      # Add return type to the dictionary, if there is one
      if return_description:
        function["returnDescription"] = return_description

  return library

##########################################################################################
#                                 CREATE ASSET COMPONENTS                                #
##########################################################################################

def generate_asset_components(environment: Environment, assets_folder: str, output_folder: str, folder_name_assets: str, json_location: str) -> None:
  """
  Creates the Markdown files for the asset components, as well as an index file which
  links to them
  """
  # List all of the assets in the asset and the dedicated example folders
  examples_folder = os.path.join(assets_folder, "examples")
  example_asset_files = assets_in_path_recursive(examples_folder)
  # Sort by shortest asset file first
  example_asset_files.sort(key=lambda file: os.stat(file).st_size)

  folder_asset_files = assets_in_path_recursive(assets_folder)
  # Sort by shortest asset file first
  folder_asset_files.sort(key=lambda file: os.stat(file).st_size)


  # Create target folder, removing any stale content from previous runs first
  assets_output_path = os.path.join(output_folder, folder_name_assets)
  if os.path.exists(assets_output_path):
    shutil.rmtree(assets_output_path)
  os.makedirs(assets_output_path)

  f = open(os.path.join(json_location, "assetComponents.json"))
  asset_categories = json.load(f)

  # Create pages for the asset component pages
  asset_component_template = environment.get_template("asset_component.html.jinja")
  asset_component_category_index_template = environment.get_template("asset_component_category_index.html.jinja")

  # Missing and found asset files
  components_info: list[dict[str, Any]] = []
  print("Handle individual components")
  for category in asset_categories:
    # Create a folder for the category
    asset_category_output_path = os.path.join(assets_output_path, category["name"])
    os.makedirs(asset_category_output_path, exist_ok=True)

    # Create a category index file
    output_category_index = asset_component_category_index_template.render(category=category)
    with open(os.path.join(asset_category_output_path, f"index.md"), "w") as f:
      f.write(output_category_index)

    # Find base class to add its members to each derived class
    base_class_name = category["name"]
    base_class: dict[str, Any] | None = None
    for asset_component in category["classes"]:
      if asset_component["name"] == base_class_name:
        base_class = asset_component
        break

    # Go through all the components in that category and print out a md file
    for asset_component in tqdm(category["classes"], desc=category["name"]):
      is_base_class = base_class is not None and asset_component["name"] == base_class["name"]
      base_class_name = base_class["name"] if base_class is not None and not is_base_class else ""
      base_class_identifier = base_class["identifier"] if base_class is not None and not is_base_class else ""

      # Add the base class members to each derived class
      # If the component is the base class
      base_class_members = group_members_by_optionality(base_class["members"]) if base_class is not None and not is_base_class else []

      grouped_members = group_members_by_optionality(asset_component["members"])

      # Find example for the asset component, if it is not a baseclass component
      examples = []
      if not is_base_class:
        examples, has_hand_written = find_asset_examples(
          assets_folder,
          category["name"],
          asset_component["name"],
          folder_asset_files,
          example_asset_files
        )

        components_info.append({
          "name": asset_component["name"],
          "category": category["name"],
          "has_example": has_hand_written
        })


      # Render component page with jinja
      output_asset_component = asset_component_template.render(
        data=asset_component,
        base_class_name=base_class_name,
        base_class_identifier=base_class_identifier,
        base_class_members=base_class_members,
        members=grouped_members,
        examples=examples
      )
      name = asset_component["name"]
      with open(os.path.join(asset_category_output_path, f"{name}.md"), "w") as f:
        f.write(output_asset_component)

  # Create index file
  index_asset_components_template = environment.get_template("asset_components_index.html.jinja")
  outputIndex = index_asset_components_template.render(asset_categories=asset_categories)
  with open(f"{assets_output_path}/index.md", "w") as f:
    f.write(outputIndex)

  # Create table for the Wiki
  components_info.sort(key=lambda component: component["name"])
  comps = ""
  for c in components_info:
    name = c["name"]
    category = c["category"]
    has_example = "Yes" if c["has_example"] else ""
    comps = f"{comps}| {name} | {category} | {has_example} |\n"

  print(f"""
Documentation Writing Overview
https://internal.openspaceproject.com/e/en/documentation-writing

| Name | Type | Has Example |
| ---- | ---- | ----------- |
{comps}
""")

##########################################################################################
#                                 CREATE SCRIPTING API                                   #
##########################################################################################

def generate_scripting_api(environment: Environment, output_folder: str, folder_name_scripting: str, json_location: str) -> None:
  """
  Creates the Markdown files for the scripting libraries, as well as an index file that
  links to them
  """
  # Create target folder
  scripting_output_path = os.path.join(output_folder, folder_name_scripting)
  os.makedirs(scripting_output_path, exist_ok=True)

  f = open(os.path.join(json_location, "scriptingApi.json"))
  scripting_api = json.load(f)

  # Create the pages for the scripting libraries
  template = environment.get_template("scripting_api.html.jinja")
  for library in scripting_api:
    # Go through all the functions in that library and print out a md file
    library = parse_doxygen_comments(library)
    output_library = template.render(library=library)
    library_name = library["fullName"]
    with open(os.path.join(scripting_output_path, f"{library_name}.md"), "w") as f:
      f.write(output_library)

  # Create index file
  index_template = environment.get_template("scripting_api_index.html.jinja")
  output_index = index_template.render(libraries=scripting_api)
  with open(os.path.join(scripting_output_path, "index.md"), "w") as f:
    f.write(output_index)

##########################################################################################
#                              CREATE RENDERABLE OVERVIEW                                #
##########################################################################################

def generate_renderable_overview(environment: Environment, output_folder: str, json_location: str) -> None:
  """
  Creates a Markdown file with a grid of pictures of the renderables and
  ScreenSpaceRenderables in OpenSpace
  """
  f = open(os.path.join(json_location, "assetComponents.json"))
  asset_categories = json.load(f)

  images: dict[str, str | None] = {}
  renderables: list[dict[str, Any]] = []
  for category in asset_categories:
    if category["name"] == "Renderable" or category["name"] == "ScreenSpaceRenderable":
      for asset_component in category["classes"]:
        if asset_component["name"] == category["name"]:
          # Base class -> ignore
          continue

        # Find example image
        image = find_asset_screenshot(asset_component["name"])
        images[asset_component["name"]] = image
        renderables.append(asset_component)

  # Create overview file
  renderable_overview = environment.get_template("renderable_overview.html.jinja")
  output_overview = renderable_overview.render(renderables=renderables, images=images)
  with open(os.path.join(output_folder, "renderable-overview.md"), "w") as f:
    f.write(output_overview)


##########################################################################################
#                                         MAIN                                           #
##########################################################################################

def generate_docs(app: Sphinx, config: Config) -> None:
  # Name variables
  json_location = "json"
  asset_examples_output = os.path.join(OUTPUT_FOLDER, "asset_examples")

  # Check if the reference has already been generated. Note that we assume that this is
  # the case if the asset examples folder exists
  reference_already_generated = os.path.exists(asset_examples_output)

  if not config.generate_reference and reference_already_generated:
    print("Skipping generating new assets examples...")
    print("To generate set 'generate_reference' to True in the conf.py file")
    return

  print("Generating dynamic documentation (the reference)")

  # Get config values
  use_github = config.assets_examples_use_github
  release_tag_or_branch = config.assets_release_tag_or_branch
  local_openspace_folder = config.assets_local_openspace_folder

  assets_folder = None
  if use_github:
    # Download assets files from OpenSpace repository
    assets_folder = clone_github_release(asset_examples_output, release_tag_or_branch)
  else:
    if local_openspace_folder == "":
      print("You need to specify a local OpenSpace folder for 'assets_folder'")
      return
    # Copy asset files from local OpenSpace folder
    assets_folder = copy_local_folder(asset_examples_output, local_openspace_folder)

  # Load jinja templates folder
  environment = Environment(loader=FileSystemLoader("templates"))

  # Generate documentation
  generate_asset_components(
    environment,
    assets_folder,
    OUTPUT_FOLDER,
    FOLDER_NAME_ASSETS,
    json_location
  )
  generate_scripting_api(environment, OUTPUT_FOLDER, FOLDER_NAME_SCRIPTING, json_location)
  generate_renderable_overview(environment, OUTPUT_FOLDER, json_location)


def hide_source_buttons(app: Sphinx, pagename: str, templatename: str,
                        context: dict[str, Any], doctree: Any) -> None:
  # The generated pages do not exist in the repository, so the theme's view and edit
  # buttons would link to a missing file on GitHub
  generated = (
    pagename == f"{OUTPUT_FOLDER}/renderable-overview" or
    pagename.startswith(f"{OUTPUT_FOLDER}/{FOLDER_NAME_ASSETS}/") or
    pagename.startswith(f"{OUTPUT_FOLDER}/{FOLDER_NAME_SCRIPTING}/")
  )
  if generated:
    context["theme_top_of_page_buttons"] = []


##########################################################################################
#                                         Sphinx setup                                   #
##########################################################################################
def setup(app: Sphinx) -> ExtensionMetadata:
  app.add_config_value('generate_reference', True, 'html', type(True))
  app.add_config_value('assets_examples_use_github', True, 'html',type(True))
  app.add_config_value('assets_release_tag_or_branch', "",'html', type(""))
  app.add_config_value('assets_local_openspace_folder', "", 'html', type(""))

  app.connect('config-inited', generate_docs)
  app.connect('html-page-context', hide_source_buttons)

  return {
    'version': '1.0',
    'env_version': 1,
    'parallel_read_safe': True,
    'parallel_write_safe': True
  }
